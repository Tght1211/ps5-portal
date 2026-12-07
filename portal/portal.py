#!/usr/bin/env python3
"""Loopback-only authenticated companion for the existing PS5 relay."""
import argparse
import calendar
from collections import deque
import contextlib
import copy
import datetime as dt
import fcntl
import hashlib
import hmac
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from flask import Flask, abort, g, jsonify, request, send_from_directory, session
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import generate_password_hash, check_password_hash

ZONE = ZoneInfo('Asia/Shanghai')
ROOT = Path.home() / 'Library/Application Support/local.console-remote.ps5-portal'
RELAY = Path.home() / 'Library/Application Support/local.console-remote.ps5-ipv6'
STATIC = Path(__file__).resolve().parent / 'static'


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_bytes())
    except FileNotFoundError:
        return default


def stamp(now=None):
    return dt.datetime.fromtimestamp(time.time() if now is None else now, dt.timezone.utc).isoformat()


@contextlib.contextmanager
def database(root):
    conn = sqlite3.connect(root / 'portal.sqlite3', timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def initialize(root):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    with database(root) as db:
        db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS traffic_hourly (hour REAL PRIMARY KEY, sent REAL, received REAL, partial INTEGER, first REAL, last REAL);
        CREATE TABLE IF NOT EXISTS preferences (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS bitrate (at REAL, value TEXT);
        CREATE TABLE IF NOT EXISTS speed (at REAL, value TEXT);
        ''')
    for p in root.glob('portal.sqlite3*'):
        p.chmod(0o600)


def record_traffic(db,start,end,sent,received,partial):
    cursor=start
    while cursor<end:
        hour=math.floor(cursor/3600)*3600
        boundary=min(end,hour+3600)
        fraction=(boundary-cursor)/(end-start)
        db.execute("""INSERT INTO traffic_hourly VALUES(?,?,?,?,?,?) ON CONFLICT(hour) DO UPDATE SET
                   sent=sent+excluded.sent,received=received+excluded.received,
                   partial=MAX(partial,excluded.partial),first=MIN(first,excluded.first),last=MAX(last,excluded.last)""",
                   (hour,sent*fraction,received*fraction,int(partial),cursor,boundary))
        cursor=boundary


def union(intervals):
    result = []
    for a, b in sorted(intervals):
        if b <= a:
            continue
        if result and a <= result[-1][1]:
            result[-1][1] = max(result[-1][1], b)
        else:
            result.append([a, b])
    return result


def bounds(kind, anchor):
    day = dt.date.fromisoformat(anchor)
    if not 2000 <= day.year <= 2100:
        raise ValueError('日期超出范围')
    if kind == 'day':
        start = day
        end = start + dt.timedelta(days=1)
        edges = [dt.datetime.combine(start, dt.time(), ZONE) + dt.timedelta(hours=h) for h in range(25)]
    elif kind == 'week':
        start = day - dt.timedelta(days=day.weekday())
        end = start + dt.timedelta(days=7)
        edges = [dt.datetime.combine(start + dt.timedelta(days=n), dt.time(), ZONE) for n in range(8)]
    elif kind == 'month':
        start = day.replace(day=1)
        end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        edges = [dt.datetime.combine(start + dt.timedelta(days=n), dt.time(), ZONE) for n in range((end-start).days+1)]
    elif kind == 'year':
        start = day.replace(month=1, day=1)
        end = start.replace(year=start.year+1)
        edges = [dt.datetime(start.year, m, 1, tzinfo=ZONE) for m in range(1,13)] + [dt.datetime(end.year,1,1,tzinfo=ZONE)]
    else:
        raise ValueError('未知统计周期')
    return start, end, edges


def statistics(raw, rows, kind, anchor, now=None):
    now = time.time() if now is None else now
    start, end, edges = bounds(kind, anchor)
    lo, hi = edges[0].timestamp(), edges[-1].timestamp()
    intervals, detail = [], []
    coverage = raw.get('coverageStartedAt')
    for item in raw.get('sessions', []):
        segments = []
        for a, b in item.get('segments', []):
            a, b = max(float(a), lo), min(float(b), hi, now)
            if b > a:
                segments.append([a,b])
                intervals.append([a,b])
        if segments or (lo <= item.get('lastSeenAt', 0) < hi):
            detail.append({'start': max(item['startedAt'],lo), 'end': min(item['lastSeenAt'],hi),
                           'seconds': sum(b-a for a,b in union(segments)),
                           'ongoing': item.get('endedAt') is None,
                           'uncertain': bool(item.get('uncertain') or item.get('partialStart')),
                           'address': item.get('address',''), 'segments':segments})
    intervals = union(intervals)
    bars = []
    for a,b in zip(edges,edges[1:]):
        left,right = a.timestamp(),b.timestamp()
        recorded = coverage is not None and right > coverage and left <= now
        seconds = sum(max(0,min(y,right)-max(x,left)) for x,y in intervals)
        sent,received,flow = 0,0,False
        partial = False
        for row in rows:
            overlap=max(0,min(row['end'],right)-max(row['start'],left))
            if overlap and row['end']>row['start']:
                frac=overlap/(row['end']-row['start'])
                sent+=row['sent']*frac
                received+=row['received']*frac
                flow=True
                partial=partial or bool(row['partial'])
        label = a.strftime('%H') if kind=='day' else (str(a.month)+'月' if kind=='year' else a.strftime('%m/%d'))
        bars.append({'key':a.date().isoformat() if kind!='day' else a.isoformat(),'label':label,
                     'seconds': seconds if recorded else None,
                     'sentBytes':round(sent) if flow else None,'receivedBytes':round(received) if flow else None,
                     'partialTraffic':partial})
    detail.sort(key=lambda x:x['start'],reverse=True)
    last=raw.get('lastTickAt')
    stale=last is None or now-last>90
    # The daily schedule uses observed intervals, not session envelopes: gaps remain gaps.
    play_periods=[{'start':a,'end':b,'seconds':b-a,
                   'ongoing':not stale and lo<=now<hi and any(
                       item['ongoing'] and abs(item['end']-b)<1 for item in detail)}
                  for a,b in intervals] if kind=='day' else []
    return {'kind':kind,'start':start.isoformat(),'end':(end-dt.timedelta(days=1)).isoformat(),'bars':bars,
            'seconds':sum(b-a for a,b in intervals) if coverage is not None and hi>coverage and lo<=now else None,
            'sentBytes':sum(x['sentBytes'] or 0 for x in bars) if any(x['sentBytes'] is not None for x in bars) else None,
            'receivedBytes':sum(x['receivedBytes'] or 0 for x in bars) if any(x['receivedBytes'] is not None for x in bars) else None,
            'sessions':detail[:500],'sessionCount':len(detail),'coverageStartedAt':coverage,
            'playPeriods':play_periods,
            'updatedAt':last,'stale':stale,'timezone':'Asia/Shanghai',
            'scope':'单朋友模式 · 本机全部远程连接；不能识别 PSN 用户',
            'note':'按已观测连接区间统计，重叠连接不重复计时；不等同实际操作游戏时间。流量为已观测下限，采样缺口不补算。'}


class LocalCookies(SecureCookieSessionInterface):
    def get_cookie_secure(self, app):
        return False


class Runtime:
    def __init__(self, root, relay):
        self.root,self.relay=root,relay
        self.lock=threading.RLock()
        self.cache={'ready':False,'sampledAt':None,'relay':{},'traffic':{},'error':None}
        self.previous=None
        self.stop=threading.Event()
        self.speed_lock=threading.Lock()
        self.speed_process=None
        self.last_speed=0
        self.console_lock=threading.Lock()
        self.console_scan_lock=threading.Lock()
        self.console_scan={'running':False,'devices':[],'error':None,'finishedAt':None}
        self.console_scan_at=None

    def console_helper(self):
        helper_dir=self.relay if (self.relay/'console_target.py').exists() else Path(__file__).resolve().parent.parent/'manager'
        if str(helper_dir) not in sys.path: sys.path.insert(0,str(helper_dir))
        import console_target
        return console_target

    def console_search_state(self):
        with self.console_scan_lock:
            return copy.deepcopy(self.console_scan)

    def start_console_search(self):
        with self.console_scan_lock:
            if self.console_scan['running'] or (self.console_scan_at is not None and time.monotonic()-self.console_scan_at<15):
                return copy.deepcopy(self.console_scan)
            self.console_scan_at=time.monotonic()
            self.console_scan={'running':True,'devices':[],'error':None,'finishedAt':None}
            def scan():
                try:
                    devices=self.console_helper().discover()
                    result={'running':False,'devices':devices,'error':None,'finishedAt':stamp()}
                except Exception:
                    result={'running':False,'devices':[],'error':'搜索暂未完成，请稍后重试。','finishedAt':stamp()}
                with self.console_scan_lock:
                    self.console_scan=result
            threading.Thread(target=scan,daemon=True).start()
            return copy.deepcopy(self.console_scan)

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.cache)

    def collect(self):
        sys.path.insert(0,str(self.relay)) if str(self.relay) not in sys.path else None
        import relay_status,relay_manager,network_monitor
        relay=relay_status.status()
        now=time.time()
        traffic={'available':False,'sentMbps':None,'receivedMbps':None,'partial':True}
        try:
            pid=relay_manager.Runtime(relay_manager.BINARY,relay_manager.PROFILE).pid()
            if pid is None:
                raise ValueError('转发服务未运行')
            cmd=subprocess.run(['/usr/bin/nettop','-n','-L','1','-x','-p',str(pid),'-J','bytes_in,bytes_out'],
                               capture_output=True,text=True,timeout=4,env={**os.environ,'LC_ALL':'C'})
            if cmd.returncode:
                raise ValueError('流量计数暂不可用')
            counts=network_monitor.parse_counters(cmd.stdout,ipaddress.ip_address(relay['host']),pid)
            now=time.time()
            previous=self.previous
            identity=(pid,relay['host'])
            if previous and previous[0]==identity and 0<now-previous[1]<=35:
                common=counts.keys() & previous[2].keys()
                partial=counts.keys()!=previous[2].keys()
                received=sent=0
                for key in common:
                    before,current=previous[2][key],counts[key]
                    if any(c<b for b,c in zip(before,current)):
                        partial=True
                        continue
                    received+=current[0]-before[0];sent+=current[1]-before[1]
                if common:
                    with database(self.root) as db:
                        record_traffic(db,previous[1],now,sent,received,partial)
                        db.execute('DELETE FROM traffic_hourly WHERE hour<?',(now-400*86400,))
                    seconds=now-previous[1]
                    traffic={'available':True,'sentMbps':sent*8/seconds/1e6,'receivedMbps':received*8/seconds/1e6,'partial':partial}
            self.previous=(identity,now,counts)
        except Exception:
            self.previous=None
        with self.lock:
            self.cache={'ready':True,'sampledAt':now,'relay':{k:relay.get(k) for k in
                        ('running','host','ps5','ps5Valid','addressValid','listenersValid','addressChange','sessions','warnings','autoStart')},
                        'traffic':traffic,'error':None}

    def loop(self):
        while not self.stop.is_set():
            try:
                self.collect()
            except Exception as exc:
                with self.lock:
                    self.cache['error']='暂时无法采集服务状态'
            self.stop.wait(10)

    def start_speed(self):
        if not self.speed_lock.acquire(False):
            return False
        try:
            if time.time()-self.last_speed<300:
                return False
            snap=self.snapshot()
            if not snap['ready'] or snap['relay'].get('sessions') or not snap['relay'].get('running'):
                return False
            if self.speed_process is not None and self.speed_process.poll() is None:
                return False
            log=open(self.root/'speed.log','ab')
            try:
                self.speed_process=subprocess.Popen(['/usr/bin/python3','-B',str(self.relay/'network_health.py'),'speed'],
                                                     stdin=subprocess.DEVNULL,stdout=log,stderr=log)
            finally:
                log.close()
            self.last_speed=time.time()
            return True
        finally:
            self.speed_lock.release()


def create_app(root=ROOT, relay=RELAY, testing=False):
    root,relay=Path(root),Path(relay)
    initialize(root)
    config=read_json(root/'config.json')
    if not config:
        raise RuntimeError('请先运行 init 创建网页账号')
    app=Flask(__name__,static_folder=str(STATIC),static_url_path='/assets')
    app.config.update(SECRET_KEY=config['secret'],SESSION_COOKIE_NAME='ps5_portal',SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Strict',PERMANENT_SESSION_LIFETIME=dt.timedelta(days=14),
                      MAX_CONTENT_LENGTH=8*1024*1024,TESTING=testing)
    app.session_interface=LocalCookies()
    runtime=Runtime(root,relay)
    app.extensions['portal_runtime']=runtime
    failures=deque();rate_lock=threading.Lock();test_slots={}
    doctor_lock=threading.Lock();doctor_state={'running':False,'result':None,'error':None}
    ddns_lock=threading.Lock()

    def find_stream_doctor():
        for candidate in (
            Path(__file__).resolve().parent.parent/'skills'/'ps5-portal'/'scripts'/'stream_doctor.py',
            relay/'stream_doctor.py',
            Path.home()/'develop'/'mine'/'ps5-portal'/'skills'/'ps5-portal'/'scripts'/'stream_doctor.py',
            Path.home()/'.agents'/'skills'/'ipv6-stream-doctor'/'scripts'/'stream_doctor.py',
        ):
            if candidate.is_file():
                return candidate
        return None

    @app.before_request
    def protect():
        g.account=read_json(root/'config.json',{})
        if session.get('authenticated') and session.get('authVersion')!=g.account.get('authVersion','initial'):
            session.clear()
        if request.path.startswith('/assets/') or request.path=='/':
            return
        if request.path not in ('/api/session','/api/login') and not session.get('authenticated'):
            abort(401)
        if request.method=='POST':
            token=session.get('csrf','')
            if not token or not hmac.compare_digest(token,request.headers.get('X-CSRF-Token','')):
                abort(403)
            origin=request.headers.get('Origin')
            expected=urlsplit(origin).netloc if origin else ''
            public_origins=g.account.get('publicOrigins',[])
            if not isinstance(public_origins,list): public_origins=[]
            if origin and expected!=request.host and origin not in public_origins:
                abort(403)
            if request.path!='/api/speed/upload' and request.content_length and request.content_length>16384:
                abort(413)

    @app.after_request
    def headers(response):
        response.headers['Cache-Control']='no-store'
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['X-Frame-Options']='DENY'
        response.headers['Referrer-Policy']='no-referrer'
        response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self' https://speed.cloudflare.com; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        return response

    @app.errorhandler(Exception)
    def error(exc):
        code=getattr(exc,'code',500)
        messages={400:'请求参数不正确',401:'请先登录',403:'页面验证已过期，请刷新后重试',404:'未找到内容',409:'当前有连接或已有测速，请空闲时重试',413:'请求数据过大',429:'操作过于频繁，请稍后重试',500:'服务暂时不可用'}
        if code==500:
            app.logger.exception('Portal request failed')
        return jsonify(error=messages.get(code,'请求未完成')),code

    @app.get('/')
    def index():
        return send_from_directory(STATIC,'index.html')

    @app.get('/api/session')
    def identity():
        session.setdefault('csrf',secrets.token_urlsafe(32))
        return jsonify(authenticated=bool(session.get('authenticated')),csrf=session['csrf'],
                       username=g.account['username'] if session.get('authenticated') else None)

    @app.post('/api/login')
    def login():
        now=time.monotonic()
        with rate_lock:
            while failures and now-failures[0]>300: failures.popleft()
            if len(failures)>=10: abort(429)
        data=request.get_json()
        if not isinstance(data,dict) or not isinstance(data.get('password'),str) or len(data['password'])>256:
            abort(400)
        valid=check_password_hash(g.account['password_hash'],data['password'])
        if data.get('username')!=g.account['username'] or not valid:
            with rate_lock: failures.append(now)
            abort(401)
        session.clear();session['authenticated']=True;session['authVersion']=g.account.get('authVersion','initial');session['csrf']=secrets.token_urlsafe(32);session.permanent=True
        return jsonify(ok=True,csrf=session['csrf'])

    @app.post('/api/logout')
    def logout():
        session.clear()
        return jsonify(ok=True)

    @app.get('/api/dashboard')
    def dashboard():
        result=runtime.snapshot()
        state=read_json(relay/'network-health-state.json',{})
        history=state.get('history',[])
        helper_dir=relay if (relay/'network_health.py').exists() else Path(__file__).resolve().parent.parent/'manager'
        if str(helper_dir) not in sys.path: sys.path.insert(0,str(helper_dir))
        import network_health
        result['recommendation']=network_health.recommendation(history,network_health.Store(relay).settings())
        result['homeSpeed']=history[-1] if history else None
        result['homeSpeedStatus']=state.get('speedStatus',{})
        result['stale']=not result['sampledAt'] or time.time()-result['sampledAt']>35
        with database(root) as db:
            pref=db.execute("SELECT value FROM preferences WHERE key='bitrate'").fetchone()
            speed_rows=db.execute('SELECT at,value FROM speed ORDER BY at DESC LIMIT 100').fetchall()
            total=db.execute('SELECT MIN(first) first,SUM(sent) sent,SUM(received) received FROM traffic_hourly').fetchone()
        result['bitrate']=json.loads(pref['value']) if pref else None
        result['clientSpeed']=None;result['internetSpeed']=None
        for row in speed_rows:
            entry=json.loads(row['value']);key='internetSpeed' if entry.get('kind')=='browser-internet' else 'clientSpeed'
            if result[key] is None: result[key]={'at':row['at'],**entry}
        result['trafficTotal']=dict(total)
        result['username']=g.account['username']
        result['scope']='单朋友共享记录 · 本机全部远程连接'
        try:
            dm=ddns_helper()
            dstat=dm.status(relay,check_dns=False)
            result['ddns']={k:dstat.get(k) for k in ('installed','enabled','running','domain','providerName','syncState')}
        except Exception:
            result['ddns']=None
        return jsonify(result)

    @app.get('/api/stats')
    def stats():
        kind=request.args.get('kind','week');anchor=request.args.get('date',dt.datetime.now(ZONE).date().isoformat())
        try:
            start,end,edges=bounds(kind,anchor)
        except (ValueError,OverflowError): abort(400)
        raw=read_json(relay/'usage-history.json',{})
        with database(root) as db:
            rows=db.execute('SELECT hour start,hour+3600 end,sent,received,partial FROM traffic_hourly WHERE hour+3600>? AND hour<?',(edges[0].timestamp(),edges[-1].timestamp())).fetchall()
        return jsonify(statistics(raw,rows,kind,anchor))

    @app.get('/api/console')
    def console_settings():
        helper=runtime.console_helper()
        try:
            return jsonify(helper.snapshot(relay/'direct.json'))
        except helper.ERRORS:
            return jsonify(error='暂时无法读取主机设置，请稍后刷新。'),503

    @app.get('/api/console/discovery')
    def console_discovery_state():
        return jsonify(runtime.console_search_state())

    @app.post('/api/console/discover')
    def console_discover():
        # A single background scan keeps requests responsive across slow tunnels.
        return jsonify(runtime.start_console_search())

    @app.post('/api/console/mode')
    @app.post('/api/console/apply')
    def console_update():
        data=request.get_json()
        if not isinstance(data,dict) or type(data.get('automatic')) is not bool:
            abort(400)
        mode_only=request.path.endswith('/mode')
        if not mode_only and (not isinstance(data.get('address'),str) or len(data['address'])>15
                              or not isinstance(data.get('hostId'),str) or len(data['hostId'])!=12):
            abort(400)
        if not runtime.console_lock.acquire(False):
            return jsonify(error='另一项主机设置正在保存，请稍后重试。'),409
        try:
            helper=runtime.console_helper()
            if mode_only:
                result=helper.set_mode(data['automatic'],config=relay/'direct.json')
            else:
                result=helper.apply(data['address'],data['hostId'],data['automatic'],config=relay/'direct.json')
                with runtime.lock:
                    runtime.cache['relay'].update(ps5=result['address'],ps5Valid=True,running=result['running'])
            return jsonify(result)
        except helper.manager.Problem as exc:
            return jsonify(error=str(exc)),422
        except helper.ERRORS:
            return jsonify(error='主机设置未能完成，请刷新并核对当前地址后重试。'),503
        finally:
            runtime.console_lock.release()

    def relay_helpers():
        helper_dir=relay if (relay/'relay_manager.py').exists() else Path(__file__).resolve().parent.parent/'manager'
        if str(helper_dir) not in sys.path: sys.path.insert(0,str(helper_dir))
        import relay_manager, relay_status
        return relay_manager, relay_status

    def ddns_helper():
        helper_dir=relay if (relay/'ddns_manager.py').exists() else Path(__file__).resolve().parent.parent/'relay'
        if str(helper_dir) not in sys.path: sys.path.insert(0,str(helper_dir))
        import ddns_manager
        return ddns_manager

    @app.get('/api/ddns')
    def ddns_status():
        dm=ddns_helper()
        try:
            return jsonify(dm.status(relay,check_dns=True))
        except Exception:
            return jsonify(error='暂时无法读取动态域名状态，请稍后刷新。'),503

    @app.post('/api/ddns/config')
    def ddns_config():
        data=request.get_json()
        if not isinstance(data,dict): abort(400)
        if not ddns_lock.acquire(False):
            return jsonify(error='动态域名配置正在应用，请稍后重试。'),409
        try:
            dm=ddns_helper()
            return jsonify(dm.save_config(data,relay))
        except dm.Problem as exc:
            return jsonify(error=str(exc)),422
        except Exception:
            return jsonify(error='保存动态域名配置失败，请稍后重试。'),503
        finally:
            ddns_lock.release()

    @app.post('/api/ddns/sync')
    def ddns_sync():
        if not ddns_lock.acquire(False):
            return jsonify(error='正在执行同步，请稍候。'),409
        try:
            dm=ddns_helper()
            return jsonify(dm.sync_now(relay))
        except dm.Problem as exc:
            return jsonify(error=str(exc)),422
        except Exception:
            return jsonify(error='触发动态域名同步失败，请稍后重试。'),503
        finally:
            ddns_lock.release()

    @app.get('/api/access')
    def access_list():
        rm,_=relay_helpers()
        try:
            return jsonify(rm.execute(['list'],config=relay/'direct.json'))
        except rm.Problem as exc:
            return jsonify(error=str(exc)),422
        except Exception:
            return jsonify(error='暂时无法读取访问权限设置，请稍后刷新。'),503

    @app.post('/api/access/mode')
    def access_mode():
        data=request.get_json()
        if not isinstance(data,dict) or type(data.get('openAccess')) is not bool:
            abort(400)
        rm,_=relay_helpers()
        try:
            mode='open' if data['openAccess'] else 'restricted'
            return jsonify(rm.execute(['access',mode],config=relay/'direct.json'))
        except rm.Problem as exc:
            return jsonify(error=str(exc)),422
        except Exception:
            return jsonify(error='切换访问模式失败，请稍后重试。'),503

    @app.post('/api/access/add')
    def access_add():
        data=request.get_json()
        if not isinstance(data,dict) or not isinstance(data.get('name'),str) or not isinstance(data.get('address'),str):
            abort(400)
        rm,_=relay_helpers()
        try:
            return jsonify(rm.execute(['add',data['name'].strip(),data['address'].strip()],config=relay/'direct.json'))
        except rm.Problem as exc:
            return jsonify(error=str(exc)),422
        except Exception:
            return jsonify(error='添加白名单设备失败，请核对公网 IPv6 格式后重试。'),503

    @app.post('/api/access/remove')
    def access_remove():
        data=request.get_json()
        if not isinstance(data,dict) or not isinstance(data.get('address'),str):
            abort(400)
        rm,_=relay_helpers()
        try:
            return jsonify(rm.execute(['remove',data['address'].strip()],config=relay/'direct.json'))
        except rm.Problem as exc:
            return jsonify(error=str(exc)),422
        except Exception:
            return jsonify(error='移除白名单设备失败，请稍后重试。'),503

    @app.post('/api/access/rename')
    def access_rename():
        data=request.get_json()
        if not isinstance(data,dict) or not isinstance(data.get('address'),str) or not isinstance(data.get('name'),str):
            abort(400)
        rm,_=relay_helpers()
        try:
            return jsonify(rm.execute(['rename',data['address'].strip(),data['name'].strip()],config=relay/'direct.json'))
        except rm.Problem as exc:
            return jsonify(error=str(exc)),422
        except Exception:
            return jsonify(error='重命名设备失败，请稍后重试。'),503

    @app.get('/api/events')
    def relay_events():
        _,rs=relay_helpers()
        try:
            return jsonify(events=rs.event_log())
        except Exception:
            return jsonify(error='暂时无法读取转发事件日志。'),503

    @app.get('/api/doctor/latest')
    def doctor_latest():
        return jsonify(running=doctor_state['running'],result=doctor_state['result'],error=doctor_state['error'])

    @app.post('/api/doctor/check')
    def doctor_check():
        script=find_stream_doctor()
        if not script:
            return jsonify(error='未找到 stream_doctor.py 诊断引擎。'),503
        if not doctor_lock.acquire(False):
            return jsonify(running=True,result=doctor_state['result'],error=None),202
        doctor_state['running']=True;doctor_state['error']=None
        try:
            rm,_=relay_helpers()
            profile=read_json(relay/'direct.json',{})
            ps5_ip=None
            try:
                ps5_ip=rm.console_target(profile)
            except Exception:
                pass
            local_proc=subprocess.run([sys.executable,'-B',str(script),'local','--json'],
                                      capture_output=True,text=True,timeout=45)
            if local_proc.returncode!=0:
                raise RuntimeError('本地网络体检未完成')
            local_data=json.loads(local_proc.stdout)
            ps5_data=None
            if ps5_ip:
                diag_proc=subprocess.run([sys.executable,'-B',str(script),'diagnose','--target',ps5_ip,'--json'],
                                         capture_output=True,text=True,timeout=45)
                if diag_proc.returncode==0:
                    ps5_data=json.loads(diag_proc.stdout)
            result={'checkedAt':stamp(),'ps5Target':ps5_ip,'local':local_data,'ps5Diagnose':ps5_data}
            doctor_state['result']=result
            return jsonify(running=False,result=result,error=None)
        except subprocess.TimeoutExpired:
            doctor_state['error']='网络体检超时，请稍后重试。'
            return jsonify(error=doctor_state['error']),504
        except Exception as exc:
            doctor_state['error']=f'网络体检执行失败：{exc}'
            return jsonify(error=doctor_state['error']),503
        finally:
            doctor_state['running']=False
            doctor_lock.release()

    @app.post('/api/account')
    def update_account():
        data=request.get_json()
        if not isinstance(data,dict): abort(400)
        current_pw=data.get('currentPassword','')
        username=data.get('username','')
        new_pw=data.get('newPassword','')
        if not isinstance(current_pw,str) or not isinstance(username,str) or not isinstance(new_pw,str):
            abort(400)
        if not current_pw or not check_password_hash(g.account['password_hash'],current_pw):
            return jsonify(error='当前密码不正确。'),403
        username=username.strip()
        if not re.fullmatch(r'[A-Za-z0-9\u3400-\u9FFF._-]{3,32}',username):
            return jsonify(error='账号需为 3–32 位中文、英文字母、数字、点、下划线或短横线。'),422
        if new_pw and not 8<=len(new_pw)<=128:
            return jsonify(error='新密码需为 8–128 个字符；留空则保持原密码。'),422
        cfg_path=root/'config.json'
        with (root/'account.lock').open('a+b') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            acc=json.loads(cfg_path.read_bytes())
            if username==acc['username'] and not new_pw:
                return jsonify(username=acc['username'],updatedAt=acc.get('updatedAt'),changed=False)
            acc['username']=username
            if new_pw: acc['password_hash']=generate_password_hash(new_pw,method='scrypt')
            acc['authVersion']=secrets.token_urlsafe(24)
            acc['updatedAt']=dt.datetime.now(dt.timezone.utc).isoformat()
            fd,tmp=tempfile.mkstemp(dir=root,prefix='.account-',suffix='.json')
            try:
                with os.fdopen(fd,'w') as out:
                    json.dump(acc,out,ensure_ascii=False);out.flush();os.fsync(out.fileno())
                os.chmod(tmp,0o600);os.replace(tmp,cfg_path)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
            g.account=acc
            session['authVersion']=acc['authVersion']
        return jsonify(username=acc['username'],updatedAt=acc.get('updatedAt'),changed=True)

    @app.post('/api/bitrate')
    def bitrate():
        data=request.get_json()
        if not isinstance(data,dict): abort(400)
        value=data.get('kbps')
        if type(value) is not int or not 500<=value<=100000 or data.get('resolution') not in ('720p','1080p') or data.get('fps') not in (30,60): abort(400)
        note=data.get('note','')
        if not isinstance(note,str) or len(note)>300: abort(400)
        entry={'kbps':value,'resolution':data['resolution'],'fps':data['fps'],'note':note,'savedAt':stamp()}
        with database(root) as db:
            db.execute("INSERT OR REPLACE INTO preferences VALUES('bitrate',?)",(json.dumps(entry,ensure_ascii=False),))
            db.execute('INSERT INTO bitrate VALUES(?,?)',(time.time(),json.dumps(entry,ensure_ascii=False)))
        return jsonify(entry)

    @app.get('/api/bitrate/history')
    def bitrate_history():
        with database(root) as db:
            return jsonify([json.loads(x['value']) for x in db.execute('SELECT value FROM bitrate ORDER BY at DESC LIMIT 20')])

    @app.post('/api/home-speed')
    def home_speed():
        if not runtime.start_speed(): abort(409)
        return jsonify(ok=True)

    @app.post('/api/speed/start')
    def speed_start():
        data=request.get_json() or {}
        kind=data.get('kind','browser-to-portal')
        if kind not in ('browser-to-portal','browser-internet'): abort(400)
        snap=runtime.snapshot()
        if not snap['ready'] or not snap.get('sampledAt') or time.time()-snap['sampledAt']>35 or snap['relay'].get('sessions'): abort(409)
        sid=hashlib.sha256(session['csrf'].encode()).hexdigest()
        now=time.monotonic()
        with rate_lock:
            for k in list(test_slots):
                if now-test_slots[k]['at']>300: del test_slots[k]
            if sid in test_slots and now-test_slots[sid]['at']<60: abort(429)
            token=secrets.token_urlsafe(24)
            test_slots[sid]={'at':now,'token':token,'down':0,'up':0,'ping':0,'kind':kind}
        return jsonify(token=token,downloadBytes=8*1024*1024,uploadBytes=4*1024*1024)

    def consume(kind,size):
        sid=hashlib.sha256(session['csrf'].encode()).hexdigest()
        with rate_lock:
            slot=test_slots.get(sid)
            if not slot or time.monotonic()-slot['at']>120 or not hmac.compare_digest(slot['token'],request.headers.get('X-Test-Token','')): abort(403)
            limits={'down':16*1024*1024,'up':8*1024*1024,'ping':10}
            if slot[kind]+size>limits[kind]: abort(429)
            slot[kind]+=size
            return slot['kind']

    @app.get('/api/speed/ping')
    def ping():
        consume('ping',1)
        return jsonify(at=stamp())

    @app.get('/api/speed/download')
    def download():
        size=8*1024*1024
        consume('down',size)
        return app.response_class(os.urandom(size),mimetype='application/octet-stream',headers={'Content-Encoding':'identity'})

    @app.post('/api/speed/upload')
    def upload():
        size=request.content_length
        if size is None or not 1<=size<=4*1024*1024: abort(400)
        consume('up',size)
        data=request.get_data(cache=False)
        if len(data)!=size: abort(400)
        return jsonify(bytes=len(data))

    @app.post('/api/speed/result')
    def speed_result():
        data=request.get_json()
        if not isinstance(data,dict): abort(400)
        for key in ('downloadMbps','uploadMbps','latencyMs'):
            v=data.get(key)
            if type(v) not in (int,float) or not math.isfinite(v) or not 0<v<1000000: abort(400)
        kind=consume('ping',1)
        if data.get('kind','browser-to-portal')!=kind: abort(400)
        entry={key:data[key] for key in ('downloadMbps','uploadMbps','latencyMs')}
        entry['kind']=kind;entry['reportedBy']='browser';entry['bytes']=12*1024*1024
        with database(root) as db:
            db.execute('INSERT INTO speed VALUES(?,?)',(time.time(),json.dumps(entry)))
            db.execute('DELETE FROM speed WHERE at<?',(time.time()-400*86400,))
        return jsonify(ok=True)
    return app


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('command',choices=('init','serve'))
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--relay',type=Path,default=RELAY)
    parser.add_argument('--credentials',type=Path)
    parser.add_argument('--port',type=int,default=8785)
    args=parser.parse_args()
    os.umask(0o077)
    if args.command=='init':
        initialize(args.root)
        path=args.root/'config.json'
        if path.exists(): raise SystemExit('账号已存在，未覆盖')
        password=secrets.token_urlsafe(16)
        config={'username':'friend','password_hash':generate_password_hash(password,method='scrypt'), 'secret':secrets.token_hex(32)}
        path.write_text(json.dumps(config));path.chmod(0o600)
        if not args.credentials: raise SystemExit('需要 --credentials 指定本地账号文件')
        args.credentials.parent.mkdir(parents=True,exist_ok=True)
        args.credentials.write_text('PS5 朋友网页\n\n本机入口：http://127.0.0.1:8785\n账号：friend\n密码：'+password+'\n\n内网穿透目标：http://127.0.0.1:8785\n公网入口请使用 HTTPS，保留原始 Host。网页端口无需向公网直接放行。\n')
        args.credentials.chmod(0o600)
        print('账号已创建；凭据写入指定本地文件。')
    else:
        from waitress import serve
        app=create_app(args.root,args.relay)
        thread=threading.Thread(target=app.extensions['portal_runtime'].loop,daemon=True);thread.start()
        serve(app,host='0.0.0.0',port=args.port,threads=6,channel_timeout=30,
              max_request_body_size=8*1024*1024,connection_limit=64,clear_untrusted_proxy_headers=True)

if __name__=='__main__':
    main()
