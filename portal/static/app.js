'use strict';
const $=id=>document.getElementById(id);
let csrf='',dashboard=null,period='day',anchor=today(),tab='overview',auth=false,initializedSettings=false,testing=false,testController=null;
let homeAt=0,chartRequest=0,toastTimer;
function today(){return new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());}
function when(value,full=false){if(value==null)return '未记录';const d=typeof value==='number'?new Date(value*1000):new Date(value);return d.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',...(full?{year:'numeric'}:{})});}
function duration(seconds){if(seconds==null)return '—';if(seconds===0)return '0 分钟';if(seconds<60)return '不足 1 分钟';const m=Math.floor(seconds/60);return m>=60?`${Math.floor(m/60)} 小时 ${m%60} 分`:`${m} 分钟`;}
function shortTime(seconds){if(seconds==null)return '—';if(seconds===0)return '0';return (seconds/3600).toFixed(seconds>=3600?1:2)+'h';}
function bytes(value){if(value==null)return '—';if(value>=1e9)return (value/1e9).toFixed(2)+' GB';if(value>=1e6)return (value/1e6).toFixed(1)+' MB';if(value>=1e3)return (value/1e3).toFixed(0)+' KB';return Math.round(value)+' B';}
function speed(value){return value==null?'—':value.toFixed(value<10?2:1)+' Mbps';}
function text(id,value){$(id).textContent=value;}
function renderHost(value){const root=$('host-ip');root.replaceChildren();if(!value){root.textContent='暂未取得有效地址';return;}const parts=value.split(':');parts.forEach((part,i)=>{root.append(document.createTextNode(part+(i<parts.length-1?':':'')));if(i<parts.length-1)root.append(document.createElement('wbr'));});}
function toast(message){text('toast',message);$('toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('toast').hidden=true,5000);}
async function api(path,body,options={}){const method=body===undefined?'GET':'POST';const headers={...options.headers};if(method==='POST'){headers['X-CSRF-Token']=csrf;headers['Content-Type']='application/json';}const response=await fetch('/api'+path,{...options,method,cache:'no-store',credentials:'same-origin',headers,...(body===undefined?{}:{body:JSON.stringify(body)})});let result;try{result=await response.json();}catch{throw Error('服务返回异常，请稍后重试');}if(!response.ok){if(response.status===401&&path!='/login'){signedOut();const renewed=await fetch('/api/session',{cache:'no-store',credentials:'same-origin'});csrf=(await renewed.json()).csrf;}throw Error(result.error||'请求未完成');}return result;}
function signedOut(){auth=false;resetConsole();setPasswordVisible(false);clearTimeout(toastTimer);$('toast').hidden=true;$('shell').hidden=true;$('login').hidden=false;initializedSettings=false;}
async function signIn(){auth=true;$('login').hidden=true;$('shell').hidden=false;$('record-date').value=anchor;await refresh();}
function switchTab(next){tab=next;document.querySelectorAll('.page').forEach(x=>x.hidden=x.id!==next);document.querySelectorAll('.bottom-nav button').forEach(x=>{x.classList.toggle('active',x.dataset.tab===next);x.setAttribute('aria-current',x.dataset.tab===next?'page':'false');});window.scrollTo({top:0,behavior:'instant'});if(next==='records')loadRecords().catch(e=>toast(e.message));if(next==='network'){loadEvents();loadDoctorLatest();}if(next==='settings'){loadConfigHistory().catch(e=>toast(e.message));loadConsole();resumeConsoleSearch();loadAccess();if(dashboard?.username&&!$('account-username').value)$('account-username').value=dashboard.username;}}
function drawChart(id,bars,kind,interactive){const root=$(id);root.replaceChildren();root.classList.toggle('dense',bars.length>12);const max=Math.max(1800,...bars.map(x=>x.seconds||0));bars.forEach((bar,index)=>{const col=document.createElement('div');col.className='chart-column';const number=document.createElement('span');number.className='chart-value';number.textContent=shortTime(bar.seconds);const block=document.createElement('button');block.className='chart-bar';if(bar.seconds==null||bar.seconds===0)block.classList.add('empty');if(bar.key.startsWith(today()))block.classList.add('current');block.style.setProperty('--bar-delay',`${index*25}ms`);block.style.height=`${Math.max(bar.seconds?3:1,(bar.seconds||0)/max*78)}%`;block.setAttribute('aria-label',`${bar.label}：${duration(bar.seconds)}`);block.title=`${bar.label} · ${duration(bar.seconds)}`;block.onclick=()=>{if(interactive&&bar.seconds!=null&&kind!=='day'){anchor=bar.key.slice(0,10);period=kind==='year'?'month':'day';$('record-date').value=anchor;setPeriod();}else toast(`${bar.label} · ${duration(bar.seconds)}`);};const label=document.createElement('span');label.className='chart-label';label.textContent=bars.length>12?(index%Math.ceil(bars.length/7)===0?bar.label:''):bar.label;col.append(number,block,label);root.append(col);});}
async function refresh(){if(!auth)return;try{const data=await api('/dashboard');dashboard=data;renderDashboard(data);if(Date.now()-homeAt>30000){await loadHome();homeAt=Date.now();}if(tab==='records')await loadRecords();if(tab==='settings'&&!consoleUI.busy)await loadConsole();}catch(e){if(auth){text('live-status','更新中断');$('live-status').className='pill warn';toast(e.message);}}}
function renderDashboard(d){text('player-name',d.username||'PLAYER');text('welcome-note',(d.username?d.username+'，':'')+'欢迎回到你的游戏空间。');const r=d.relay||{};const ready=r.running&&r.addressValid&&r.listenersValid&&r.ps5Valid&&!d.stale&&!d.error;text('live-status',ready?'主机就绪':d.stale?'等待新状态':'需要检查');$('live-status').className='pill '+(ready?'good':'warn');renderHost(r.host);$('copy-ip').disabled=!r.host||!r.addressValid;text('ps5-state',r.ps5Valid?'PS5 已验证':r.ps5?'PS5 暂未响应':'主机待核对');text('updated',d.sampledAt?'更新于 '+when(d.sampledAt).split(' ').pop():'等待更新');
 const change=r.addressChange;const event=change?`${change.changedAt}|${change.newHost}`:null;const previous=localStorage.getItem('ps5.lastSeenHost');const key=event||r.host;if(r.host&&((event&&localStorage.getItem('ps5.ackHost')!==event)||(previous&&previous!==r.host))){$('address-change').hidden=false;text('change-detail',`${change?when(change.changedAt,true):'刚刚'} 更新。请复制下方新地址填写到串流软件，无需重新配对。`);$('ack-change').onclick=()=>{localStorage.setItem('ps5.ackHost',key);$('address-change').hidden=true;};}if(r.host)localStorage.setItem('ps5.lastSeenHost',r.host);
 document.querySelector('.hero').classList.toggle('is-ready',!!ready);const sessions=r.sessions||[];document.querySelector('.inline-state').classList.toggle('is-connected',sessions.length>0);text('connection-title',sessions.length?`${sessions.length} 个远程来源已连接`:'当前没有远程连接');text('connection-detail',sessions.length?'正在自动记录连接时段。':'连接后会自动出现，无需登记设备。');
 const t=d.traffic||{};const available=t.available&&!d.stale;text('live-sent',available?speed(t.sentMbps):'—');text('live-received',available?speed(t.receivedMbps):'—');text('traffic-live',available?(t.partial?'部分采样':'实时使用量'):'等待完整采样');
 const hs=d.homeSpeed||{};text('home-up',speed(hs.uploadMbps));text('home-down',speed(hs.downloadMbps));text('home-speed-note',hs.completedAt?`${when(hs.completedAt,true)} · ${hs.provider}${hs.warning?' · '+hs.warning:''}`:'尚无测速记录');text('home-speed-state',d.homeSpeedStatus?.message||'正在连接时不会启动测速。');$('home-test').disabled=sessions.length>0||d.stale||d.homeSpeedStatus?.state==='running';
 const cs=d.clientSpeed||{};text('client-down',speed(cs.downloadMbps));text('client-up',speed(cs.uploadMbps));text('client-latency',cs.latencyMs?`响应时间 ${cs.latencyMs.toFixed(0)} ms · ${when(cs.at)}`:'响应时间 —');if(!testing){$('client-test').disabled=sessions.length>0||d.stale;text('client-test-state',sessions.length?'正在串流，结束后可测试网页线路。':cs.at?`上次：${when(cs.at)} · 浏览器上报，约 12 MB 的短时采样。`:'一次约 12 MB，请在游戏空闲时测试。');}else if(sessions.length){testController?.abort();}
 const internet=d.internetSpeed||{};text('internet-down',speed(internet.downloadMbps));text('internet-up',speed(internet.uploadMbps));text('internet-latency',internet.latencyMs?`响应时间 ${internet.latencyMs.toFixed(0)} ms · ${when(internet.at)}`:'响应时间 —');
 if(!testing){$('internet-test').disabled=sessions.length>0||d.stale;text('internet-test-state',sessions.length?'正在串流，结束后可测试。':internet.at?`上次：${when(internet.at)} · Cloudflare 单连接采样，浏览器上报。`:'一次约 12 MB；点击后向 Cloudflare 发送测速请求。');}
 const advice=d.recommendation||{};text('recommended-kbps',advice.bitrateKbps?advice.bitrateKbps.toLocaleString():'—');text('recommended-resolution',advice.resolution||'—');text('recommended-fps',advice.fps||'—');text('recommendation-meta',advice.bitrateKbps?(advice.provisional?'暂无近期测速 · 参考起点':'基于近期测速 · 参考程度：'+(advice.confidence==='medium'?'中':'低')):'当前无法给出有效建议');text('recommendation-reason',advice.reason||'等待本地 App 的健康数据。');$('copy-recommendation').disabled=!advice.bitrateKbps;
 if(!initializedSettings&&d.bitrate){$('bitrate').value=d.bitrate.kbps;$('resolution').value=d.bitrate.resolution;$('fps').value=d.bitrate.fps;$('bitrate-note').value=d.bitrate.note;initializedSettings=true;}if(d.bitrate)text('bitrate-saved','已保存 '+when(d.bitrate.savedAt,true)+' · 需在串流软件手动应用');}
async function loadHome(){const date=today();const [day,week,month]=await Promise.all([api(`/stats?kind=day&date=${date}`),api(`/stats?kind=week&date=${date}`),api(`/stats?kind=month&date=${date}`)]);text('today-time',duration(day.seconds));text('today-sessions',day.stale?'记录更新暂时延迟':`${day.sessionCount} 段连接 · 已观测区间`);text('week-total',duration(week.seconds));text('month-traffic',bytes(month.sentBytes));drawChart('home-chart',week.bars,'week',false);renderSchedule('today-schedule',day,true);}
function setPeriod(){document.querySelectorAll('[data-period]').forEach(x=>x.classList.toggle('active',x.dataset.period===period));loadRecords().catch(e=>toast(e.message));}
async function loadRecords(){const serial=++chartRequest;const d=await api(`/stats?kind=${period}&date=${anchor}`);if(serial!==chartRequest)return;text('period-label',d.start===d.end?d.start:`${d.start} — ${d.end}`);text('period-time',duration(d.seconds));text('period-meta',`${d.sessionCount} 段连接${d.stale?' · 采样更新延迟':''}`);text('period-sent',bytes(d.sentBytes));text('period-received',bytes(d.receivedBytes));text('session-count',`${d.sessionCount} 段`);drawChart('record-chart',d.bars,period,true);$('next').disabled=d.end>=today();renderSessions(d);$('daily-play-card').hidden=period!=='day';if(period==='day'){text('daily-play-title',d.start===today()?'今天的游玩时段':d.start+' · 游玩时段');text('daily-play-count',`${(d.playPeriods||[]).length} 个时段`);renderSchedule('day-schedule',d,false);}text('coverage-note',`${d.coverageStartedAt?'记录始于 '+when(d.coverageStartedAt,true)+'。':'尚未开始记录。'}保留最近 400 天。${d.note} ${d.scope}`);}
function renderSessions(d){const root=$('sessions');root.replaceChildren();if(!d.sessions.length){const empty=document.createElement('div');empty.className='empty-state';empty.textContent=d.seconds==null?'这个时间段尚未记录。':'这个时间段没有观测到连接。';root.append(empty);return;}d.sessions.slice(0,60).forEach(row=>{const card=document.createElement('article');card.className='session-row';const head=document.createElement('div');head.className='session-row-head';const time=document.createElement('strong');time.textContent=period==='day'?`${timeOfDay(row.start,d.start)} — ${timeOfDay(row.end,d.start,true)}`:`${when(row.start)} — ${when(row.end)}`;const amount=document.createElement('span');amount.className='accent';amount.textContent=duration(row.seconds);head.append(time,amount);card.append(head);if(period==='day'){const line=document.createElement('div');line.className='timeline';const start=new Date(d.start+'T00:00:00+08:00').getTime()/1000;row.segments.forEach(([a,b])=>{const seg=document.createElement('div');seg.className='timeline-part';seg.style.left=`${(a-start)/864}%`;seg.style.width=`${Math.max(.3,(b-a)/864)}%`;line.append(seg);});card.append(line);}const note=document.createElement('p');note.className='muted';note.textContent=row.ongoing?(d.stale?'上次记录时仍在连接，等待新采样。':'仍在连接，时长统计到最近一次采样。'):(row.uncertain?'部分边界未确认，仅统计已观测区间。':'已结束连接');if(row.end-row.start-row.seconds>1)note.textContent+=' 中间含未记录区间，具体以上方游玩时段为准。';const address=document.createElement('p');address.className='session-ip';address.textContent=row.address;card.append(note,address);root.append(card);});if(d.sessionCount>60){const note=document.createElement('p');note.className='fine';note.textContent='这里只展示最近 60 段；总计与图表包含完整周期。请选择具体日期查看。';root.append(note);}}
function setPasswordVisible(visible){
 const field=$('password'),button=$('toggle-password');
 field.type=visible?'text':'password';
 button.setAttribute('aria-pressed',String(visible));
 button.setAttribute('aria-label',visible?'隐藏密码':'显示密码');
 button.title=visible?'隐藏密码':'显示密码';
 button.querySelector('use').setAttribute('href',visible?'#i-eye-off':'#i-eye');
}
$('toggle-password').onclick=()=>setPasswordVisible($('password').type==='password');
function openToday(){
 anchor=today();period='day';$('record-date').value=anchor;
 document.querySelectorAll('[data-period]').forEach(x=>x.classList.toggle('active',x.dataset.period==='day'));
 switchTab('records');
}
function timeOfDay(value,date,end=false){
 const start=new Date(date+'T00:00:00+08:00').getTime()/1000;
 if(end&&value>=start+86400)return '24:00';
 return new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(value*1000));
}
function renderSchedule(id,data,compact){
 const root=$(id);root.replaceChildren();
 const periods=data.playPeriods||[];
 if(!periods.length){const empty=document.createElement('p');empty.className='schedule-empty';empty.textContent=data.seconds==null?'这一天还没有记录。':'这一天暂未观测到游玩连接。';root.append(empty);return;}
 const start=new Date(data.start+'T00:00:00+08:00').getTime()/1000;
 const chart=document.createElement('div');chart.className='day-timeline';chart.setAttribute('aria-label',data.start+' 24 小时游玩时间轴');
 const track=document.createElement('div');track.className='day-track';
 const list=document.createElement('div');list.className='play-period-list';
 const visible=compact?periods.slice(-4):periods;
 periods.forEach((row,index)=>{
  const mark=document.createElement('button');mark.type='button';mark.className='day-period'+(row.ongoing?' ongoing':'');
  mark.style.left=`${Math.max(0,(row.start-start)/864)}%`;mark.style.width=`${Math.min(100,(row.end-row.start)/864)}%`;
  const range=`${timeOfDay(row.start,data.start)} — ${timeOfDay(row.end,data.start,true)}`;
  mark.title=range+' · '+duration(row.seconds);mark.setAttribute('aria-label',mark.title+(row.ongoing?' · 进行中':''));
  mark.onclick=()=>{const target=document.getElementById(`${id}-period-${index}`);if(target){target.scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth',block:'center'});target.focus({preventScroll:true});}else openToday();};
  track.append(mark);
 });
 const ticks=document.createElement('div');ticks.className='day-ticks';['00:00','06:00','12:00','18:00','24:00'].forEach(value=>{const tick=document.createElement('span');tick.textContent=value;ticks.append(tick);});
 chart.append(track,ticks);root.append(chart);
 visible.forEach((row,i)=>{
  const index=compact?periods.length-visible.length+i:i;
  const item=document.createElement('article');item.className='play-period-row';item.id=`${id}-period-${index}`;item.tabIndex=-1;
  const marker=document.createElement('span');marker.className='period-marker'+(row.ongoing?' ongoing':'');marker.setAttribute('aria-hidden','true');
  const info=document.createElement('div');info.className='period-info';
  const range=document.createElement('strong');range.textContent=`${timeOfDay(row.start,data.start)} — ${row.ongoing?'进行中':timeOfDay(row.end,data.start,true)}`;
  const note=document.createElement('p');note.className='fine';note.textContent=row.ongoing?`已记录至 ${timeOfDay(row.end,data.start,true)}`:data.stale&&data.start===today()?'已观测区间 · 等待新采样':'已观测连接区间';
  const amount=document.createElement('span');amount.className='period-duration';amount.textContent=duration(row.seconds);
  info.append(range,note);item.append(marker,info,amount);list.append(item);
 });
 root.append(list);
 if(compact&&periods.length>visible.length){const note=document.createElement('p');note.className='fine';note.textContent=`显示最近 ${visible.length} 段，共 ${periods.length} 段；点击「查看全部」展开。`;root.append(note);}
}
async function loadConfigHistory(){const rows=await api('/bitrate/history');const root=$('bitrate-history');root.replaceChildren();if(!rows.length){const p=document.createElement('p');p.className='muted';p.textContent='保存后会在这里留下记录。';root.append(p);}rows.forEach(row=>{const card=document.createElement('article');card.className='session-row';const title=document.createElement('strong');title.textContent=`${row.kbps.toLocaleString()} kbps · ${row.resolution} / ${row.fps} FPS`;const at=document.createElement('p');at.className='muted';at.textContent=when(row.savedAt,true);const note=document.createElement('p');note.className='muted';note.textContent=row.note;card.append(title,at,note);root.append(card);});}
function movePeriod(step){const d=new Date(anchor+'T12:00:00Z');if(period==='day')d.setUTCDate(d.getUTCDate()+step);if(period==='week')d.setUTCDate(d.getUTCDate()+7*step);if(period==='month'){d.setUTCDate(1);d.setUTCMonth(d.getUTCMonth()+step);}if(period==='year'){d.setUTCDate(1);d.setUTCMonth(0);d.setUTCFullYear(d.getUTCFullYear()+step);}anchor=d.toISOString().slice(0,10);$('record-date').value=anchor;setPeriod();}
async function runClientTest(internet=false){
 testing=true;testController=new AbortController();$('client-test').disabled=true;$('internet-test').disabled=true;
 const stateId=internet?'internet-test-state':'client-test-state';const cancelId=internet?'cancel-internet-test':'cancel-test';$(cancelId).hidden=false;
 const kind=internet?'browser-internet':'browser-to-portal';let timeout;
 try{
  const setup=await api('/speed/start',{kind});const headers={'X-Test-Token':setup.token};
  const opts={credentials:internet?'omit':'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:testController.signal,headers:internet?{}:headers};
  timeout=setTimeout(()=>testController.abort(),60000);text(stateId,'正在测量响应时间…');const times=[];
  for(let n=0;n<5;n++){const start=performance.now();const url=internet?'https://speed.cloudflare.com/__down?bytes=0&n='+n:'/api/speed/ping?sample='+n;const r=await fetch(url,opts);if(!r.ok)throw Error('测速节点暂不可用');await r.arrayBuffer();times.push(performance.now()-start);}
  text(stateId,'正在下载测试数据…');let start=performance.now();let r=await fetch(internet?'https://speed.cloudflare.com/__down?bytes='+setup.downloadBytes:'/api/speed/download',opts);if(!r.ok)throw Error('下载测试未完成');const buffer=await r.arrayBuffer();let elapsed=(performance.now()-start)/1000;if(buffer.byteLength!==setup.downloadBytes)throw Error('下载数据不完整');const download=buffer.byteLength*8/elapsed/1e6;
  text(stateId,'正在上传测试数据…');const payload=new Uint8Array(setup.uploadBytes);for(let n=0;n<payload.length;n+=65536)crypto.getRandomValues(payload.subarray(n,Math.min(n+65536,payload.length)));
  start=performance.now();r=await fetch(internet?'https://speed.cloudflare.com/__up':'/api/speed/upload',{...opts,method:'POST',headers:internet?{'Content-Type':'application/octet-stream'}:{...headers,'X-CSRF-Token':csrf,'Content-Type':'application/octet-stream'},body:payload});if(!r.ok)throw Error('上传测试未完成');
  if(internet){await r.arrayBuffer();}else{const accepted=await r.json();if(accepted.bytes!==payload.length)throw Error('上传数据不完整');}
  elapsed=(performance.now()-start)/1000;const upload=payload.length*8/elapsed/1e6;times.sort((a,b)=>a-b);
  await api('/speed/result',{downloadMbps:download,uploadMbps:upload,latencyMs:times[2],kind},{headers});toast(internet?'互联网采样已保存':'网页线路测速已保存');
 }catch(e){toast(e.name==='AbortError'?'测速已停止，未保存不完整结果':(internet?'互联网测速未完成，可能无法连接 Cloudflare。':'')+e.message);}
 finally{clearTimeout(timeout);testing=false;testController=null;$(cancelId).hidden=true;await refresh();}
}
$('login-form').onsubmit=async e=>{e.preventDefault();const button=e.submitter;button.disabled=true;text('login-error','');try{const result=await api('/login',{username:$('username').value.trim(),password:$('password').value});csrf=result.csrf;$('password').value='';setPasswordVisible(false);await signIn();}catch(e){text('login-error',e.message);}finally{button.disabled=false;}};
$('logout').onclick=async()=>{try{await api('/logout',{});signedOut();const s=await api('/session');csrf=s.csrf;}catch(e){toast(e.message);}};
$('copy-ip').onclick=async()=>{try{await navigator.clipboard.writeText(dashboard.relay.host);toast('IPv6 已复制，请粘贴到串流软件');}catch{const range=document.createRange();range.selectNodeContents($('host-ip'));const sel=getSelection();sel.removeAllRanges();sel.addRange(range);toast('已选中地址，请长按复制');}};
document.querySelectorAll('[data-tab]').forEach(button=>button.onclick=e=>{e.preventDefault();switchTab(button.dataset.tab);});
document.querySelectorAll('[data-period]').forEach(button=>button.onclick=()=>{period=button.dataset.period;setPeriod();});
$('record-date').onchange=()=>{if($('record-date').value){anchor=$('record-date').value;setPeriod();}};$('previous').onclick=()=>movePeriod(-1);$('next').onclick=()=>movePeriod(1);$('go-today').onclick=openToday;$('open-today').onclick=openToday;
$('bitrate-form').onsubmit=async e=>{e.preventDefault();const button=e.submitter;button.disabled=true;try{await api('/bitrate',{kbps:Number($('bitrate').value),resolution:$('resolution').value,fps:Number($('fps').value),note:$('bitrate-note').value.trim()});initializedSettings=true;toast('配置记录已保存，请在串流软件手动应用');await refresh();await loadConfigHistory();}catch(e){toast(e.message);}finally{button.disabled=false;}};
$('home-test').onclick=async()=>{try{await api('/home-speed',{});toast('已提交家中测速，页面会自动更新');$('home-test').disabled=true;setTimeout(refresh,1500);}catch(e){toast(e.message);}};
$('client-test').onclick=()=>runClientTest(false);$('internet-test').onclick=()=>runClientTest(true);$('cancel-test').onclick=()=>testController?.abort();$('cancel-internet-test').onclick=()=>testController?.abort();
document.addEventListener('visibilitychange',()=>{if(document.hidden&&testing)testController?.abort();if(!document.hidden&&auth)refresh();});
setInterval(()=>{if(auth&&!document.hidden)refresh();},10000);
(async()=>{try{const s=await api('/session');csrf=s.csrf;if(s.authenticated)await signIn();}catch(e){text('login-error',e.message);}})();

$('copy-recommendation').onclick=async()=>{try{await navigator.clipboard.writeText(String(dashboard.recommendation.bitrateKbps));toast('建议码率已复制，请在串流软件手动应用');}catch{toast('复制失败，请手动选择上方的建议码率');}};

const consoleUI={loaded:false,busy:false,dirty:false,hostId:'',name:'',automatic:true,devices:[],scanTimer:null,scanning:false,serial:0};
function consoleNotice(id,message){text(id,message||'');$(id).hidden=!message;}
function resetConsole(){clearTimeout(consoleUI.scanTimer);consoleUI.scanTimer=null;consoleUI.serial++;consoleUI.loaded=false;consoleUI.dirty=false;consoleUI.devices=[];consoleUI.scanning=false;$('console-controls').disabled=true;$('console-devices').replaceChildren();consoleNotice('console-message','');consoleNotice('console-error','');}
function consoleButtons(){
 $('console-controls').disabled=consoleUI.busy||!consoleUI.loaded;
 $('console-refresh').disabled=consoleUI.busy;
 $('console-save-mode').disabled=$('console-auto').checked===consoleUI.automatic;
 $('console-search').disabled=consoleUI.scanning;
 $('console-apply').disabled=!$('console-ip').value.trim()||!consoleUI.hostId;
 $('console-card').setAttribute('aria-busy',String(consoleUI.busy));
}
function renderConsole(data,force=false){
 text('console-current-ip',data.address);text('console-mode-badge',data.automatic?'自动跟随':'手动模式');
 const watch=data.watch;const detail=!data.automatic?'自动切换已关闭，当前地址保持不变。':watch?.message||'已开启自动发现，等待下一次后台检查。';
 text('console-watch',detail+(watch?.checkedAt&&data.automatic?' · 检查于 '+when(watch.checkedAt,true):''));
 consoleUI.automatic=data.automatic;
 if(force||!consoleUI.dirty){$('console-auto').checked=data.automatic;$('console-ip').value=data.address;consoleUI.hostId=data.hostId;consoleUI.name=data.name;consoleUI.dirty=false;text('console-selected',`所选主机：${data.name} · ID ${data.hostId}`);}
 consoleUI.loaded=true;renderConsoleDevices();consoleButtons();
}
async function loadConsole(force=false){
 if(!auth||consoleUI.busy)return;
 const serial=++consoleUI.serial;
 try{const data=await api('/console');if(!auth||serial!==consoleUI.serial)return;renderConsole(data,force);if(force)consoleNotice('console-error','');}
 catch(e){if(auth&&serial===consoleUI.serial)consoleNotice('console-error',e.message);}
}
function renderConsoleDevices(){
 const root=$('console-devices');root.replaceChildren();
 for(const device of consoleUI.devices){
  const selected=device.hostId===consoleUI.hostId&&device.address===$('console-ip').value.trim();
  const row=document.createElement('div');row.className='console-device'+(selected?' selected':'');
  const info=document.createElement('div'),name=document.createElement('strong'),detail=document.createElement('p');
  name.textContent=`${device.name} · ${device.state}`;detail.textContent=`${device.address} · ID ${device.hostId}`;info.append(name,detail);
  const button=document.createElement('button');button.type='button';button.className='text-button';button.textContent=selected?'已选择':'选择';button.setAttribute('aria-label',`选择 ${device.name} ${device.address}`);
  button.onclick=()=>{consoleUI.hostId=device.hostId;consoleUI.name=device.name;$('console-ip').value=device.address;consoleUI.dirty=true;text('console-selected',`所选主机：${device.name} · ID ${device.hostId}`);consoleNotice('console-message','');renderConsoleDevices();consoleButtons();};
  row.append(info,button);root.append(row);
 }
}
function showConsoleScan(data){
 consoleUI.scanning=data.running;consoleUI.devices=data.devices||[];renderConsoleDevices();consoleButtons();
 text('console-search-state',data.running?'正在由家中的 Mac 搜索两个网段…':data.error||(!data.finishedAt?'搜索由家中的 Mac 执行，通常需要数秒。':consoleUI.devices.length?`找到 ${consoleUI.devices.length} 台 PS5 · ${when(data.finishedAt,true)}`:'两个网段内未找到 PS5。请确认主机已开机或处于联网待机，并能被家中的 Mac 访问。'));
 clearTimeout(consoleUI.scanTimer);if(data.running&&auth)consoleUI.scanTimer=setTimeout(resumeConsoleSearch,1200);
}
async function resumeConsoleSearch(){
 if(!auth)return;
 try{const result=await api('/console/discovery');if(auth)showConsoleScan(result);}
 catch(e){if(auth){consoleUI.scanning=false;consoleButtons();text('console-search-state',e.message+' 可点击搜索重试。');}}
}
async function searchConsoles(){
 if(consoleUI.scanning||consoleUI.busy)return;
 consoleUI.scanning=true;consoleButtons();text('console-search-state','正在启动搜索…');consoleNotice('console-error','');
 try{const result=await api('/console/discover',{});if(auth)showConsoleScan(result);}
 catch(e){if(auth){consoleUI.scanning=false;consoleButtons();consoleNotice('console-error',e.message);}}
}
async function saveConsole(modeOnly){
 if(consoleUI.busy||!consoleUI.loaded)return;
 consoleUI.busy=true;consoleUI.serial++;consoleButtons();consoleNotice('console-error','');consoleNotice('console-message',modeOnly?'正在保存模式…':'正在验证 PS5 身份并应用转发…');
 const data={automatic:$('console-auto').checked};if(!modeOnly){data.address=$('console-ip').value.trim();data.hostId=consoleUI.hostId;}
 try{
  const result=await api(modeOnly?'/console/mode':'/console/apply',data);if(!auth)return;
  renderConsole(result,true);
  consoleNotice('console-message',modeOnly?(result.automatic?'已开启自动发现，与本地 App 同步生效。':'已关闭自动切换，保留当前转发地址。'):(result.running?'已验证 PS5 身份并应用转发设置。':'已验证并保存设置，转发服务当前未运行，启动后生效。'));
  await refresh();
 }catch(e){if(auth){consoleNotice('console-message','');consoleNotice('console-error',e.message);}}
 finally{consoleUI.busy=false;consoleButtons();}
}
$('console-auto').onchange=()=>{consoleUI.dirty=true;consoleNotice('console-message','');consoleButtons();};
$('console-ip').oninput=()=>{consoleUI.dirty=true;consoleNotice('console-message','');renderConsoleDevices();consoleButtons();};
$('console-refresh').onclick=()=>{loadConsole(true);resumeConsoleSearch();};
$('console-search').onclick=searchConsoles;
$('console-save-mode').onclick=()=>saveConsole(true);
$('console-apply').onclick=()=>saveConsole(false);

const accessUI={loaded:false,busy:false,openAccess:true,devices:[]};
function accessNotice(id,msg){text(id,msg||'');$(id).hidden=!msg;}
function updateAccessButtons(){
 $('access-mode-open').disabled=accessUI.busy||!accessUI.loaded;
 $('access-mode-restricted').disabled=accessUI.busy||!accessUI.loaded;
 $('access-mode-open').classList.toggle('active',accessUI.loaded&&accessUI.openAccess);
 $('access-mode-restricted').classList.toggle('active',accessUI.loaded&&!accessUI.openAccess);
}
function renderAccess(data){
 accessUI.loaded=true;accessUI.openAccess=!!data.openAccess;accessUI.devices=data.devices||[];
 const badge=$('access-mode-badge');
 badge.textContent=accessUI.openAccess?'开放模式':'白名单保护';
 badge.className='pill '+(accessUI.openAccess?'warn':'good');
 text('access-mode-desc',accessUI.openAccess?'当前允许所有公网 IPv6 连入转发端口（由 PS5 账号验证保护）。如需严格限制来源，可切至白名单模式。':'已启用严格白名单：仅下方已登记的公网 IPv6 设备可连入家中 PS5。');
 updateAccessButtons();
 text('access-count',`已登记 ${accessUI.devices.length} 台设备`);
 const root=$('access-devices');root.replaceChildren();
 if(!accessUI.devices.length){const empty=document.createElement('div');empty.className='empty-pill';empty.textContent='暂未登记白名单设备，可在下方添加公网 IPv6。';root.append(empty);return;}
 for(const dev of accessUI.devices){
  const row=document.createElement('div');row.className='device-tile';
  const info=document.createElement('div'),name=document.createElement('strong'),ip=document.createElement('p');
  name.textContent=dev.name;ip.textContent=dev.address;info.append(name,ip);
  const actions=document.createElement('div');actions.className='device-tile-actions';
  const cp=document.createElement('button');cp.type='button';cp.className='chip-btn';cp.textContent='复制';
  cp.onclick=async()=>{try{await navigator.clipboard.writeText(dev.address);toast('已复制白名单 IPv6');}catch{toast('复制失败');}};
  const rm=document.createElement('button');rm.type='button';rm.className='chip-btn danger';rm.textContent='移除';
  rm.onclick=async()=>{if(accessUI.busy)return;accessUI.busy=true;updateAccessButtons();accessNotice('access-error','');accessNotice('access-message','正在移除并重载转发…');try{const res=await api('/access/remove',{address:dev.address});renderAccess(res);accessNotice('access-message','已移除设备并生效。');}catch(e){accessNotice('access-message','');accessNotice('access-error',e.message);}finally{accessUI.busy=false;updateAccessButtons();}};
  actions.append(cp,rm);row.append(info,actions);root.append(row);
 }
}
async function loadAccess(){
 if(!auth||accessUI.busy)return;
 try{const data=await api('/access');if(auth)renderAccess(data);}
 catch(e){if(auth)accessNotice('access-error',e.message);}
}
async function switchAccessMode(nextOpen){
 if(accessUI.busy||!accessUI.loaded||nextOpen===accessUI.openAccess)return;
 if(!nextOpen&&!accessUI.devices.length){accessNotice('access-error','白名单为空时切换为受限模式会拒绝全部外部连接，请先在下方添加至少一个公网 IPv6 设备。');return;}
 accessUI.busy=true;updateAccessButtons();accessNotice('access-error','');accessNotice('access-message','正在切换访问模式并重载转发…');
 try{const res=await api('/access/mode',{openAccess:nextOpen});renderAccess(res);accessNotice('access-message',res.openAccess?'已切换为开放模式。':'已切换为白名单模式，仅白名单 IPv6 可连入。');}
 catch(e){accessNotice('access-message','');accessNotice('access-error',e.message);}
 finally{accessUI.busy=false;updateAccessButtons();}
}
$('access-refresh').onclick=()=>{accessNotice('access-error','');accessNotice('access-message','');loadAccess();};
$('access-mode-open').onclick=()=>switchAccessMode(true);
$('access-mode-restricted').onclick=()=>switchAccessMode(false);
$('access-add-form').onsubmit=async e=>{
 e.preventDefault();if(accessUI.busy)return;
 const btn=e.submitter;btn.disabled=true;accessUI.busy=true;updateAccessButtons();accessNotice('access-error','');accessNotice('access-message','正在验证并添加白名单设备…');
 try{const res=await api('/access/add',{name:$('access-name').value.trim(),address:$('access-ip').value.trim()});$('access-name').value='';$('access-ip').value='';renderAccess(res);accessNotice('access-message','已添加白名单设备。');}
 catch(err){accessNotice('access-message','');accessNotice('access-error',err.message);}
 finally{accessUI.busy=false;btn.disabled=false;updateAccessButtons();}
};
function parseEventLine(line){
 const m=line.match(/^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s{2,}(\S+)(?:\s{2,}(.*))?$/);
 if(!m)return {time:'',kind:'日志',tone:'neutral',detail:line};
 const [,t,kind,detail='']=m;
 let tone='neutral';
 if(kind.includes('转发'))tone='good';
 else if(kind.includes('拒绝')||kind.includes('错误'))tone='bad';
 else if(kind.includes('启动'))tone='accent';
 return {time:t.slice(5),kind,tone,detail};
}
async function loadEvents(){
 if(!auth)return;
 const root=$('relay-events');
 try{
  const data=await api('/events');const list=data.events||[];root.replaceChildren();
  text('events-count',`${list.length} 条`);
  if(!list.length){const empty=document.createElement('div');empty.className='empty-pill';empty.textContent='暂无转发事件记录。';root.append(empty);return;}
  for(const raw of list){
   const ev=parseEventLine(raw);
   const row=document.createElement('div');row.className='event-row';
   const tm=document.createElement('span');tm.className='event-time';tm.textContent=ev.time||'—';
   const badge=document.createElement('span');badge.className='event-badge '+ev.tone;badge.textContent=ev.kind;
   const detail=document.createElement('span');detail.className='event-detail';detail.textContent=ev.detail;
   row.append(tm,badge,detail);root.append(row);
  }
 }catch(e){root.replaceChildren();const p=document.createElement('p');p.className='error';p.textContent=e.message;root.append(p);}
}
$('events-refresh').onclick=()=>loadEvents();
function setKpiTone(id,tone){const el=$(id);if(!el)return;el.classList.remove('good','warn','bad');if(tone)el.classList.add(tone);}
function renderDoctor(payload){
 const r=payload?.result;const badge=$('doctor-badge');
 if(!r){badge.textContent=payload?.running?'体检中…':'待体检';badge.className='pill';return;}
 const ps5=r.ps5Diagnose?.concurrent_ping_stats?.target_ps5;
 const gw=r.local?.gateway_ping?.stats;
 const wifi=r.local?.wifi||{};
 const v6Map=r.local?.public_ipv6_baseline||{};
 const v6First=Object.values(v6Map)[0]?.stats;
 let overallOk=true;
 if(ps5){
  const good=ps5.loss_pct===0&&ps5.p95_ms<15;
  const bad=ps5.loss_pct>=2||ps5.p95_ms>=50;
  overallOk=overallOk&&good;
  setKpiTone('kpi-ps5',good?'good':bad?'bad':'warn');
  text('doctor-ps5',`${ps5.avg_ms} ms · ${ps5.loss_pct}%`);
  text('doctor-ps5-detail',`${r.ps5Target||'PS5'} · P95 ${ps5.p95_ms}ms · 抖动 ${ps5.jitter_ms}ms`);
 }else{
  setKpiTone('kpi-ps5','warn');overallOk=false;
  text('doctor-ps5','未测得');text('doctor-ps5-detail',r.ps5Target?`目标 ${r.ps5Target} 未响应`:'未配置 PS5 目标');
 }
 if(gw){
  const good=gw.loss_pct===0&&gw.p95_ms<20;
  overallOk=overallOk&&good;
  setKpiTone('kpi-gw',good?'good':'warn');
  text('doctor-gw',`${gw.avg_ms} ms · ${gw.loss_pct}%`);
  text('doctor-gw-detail',`P95 ${gw.p95_ms}ms · 最大 ${gw.max_ms}ms · 抖动 ${gw.jitter_ms}ms`);
 }
 if(wifi.connected){
  const good=wifi.band==='5GHz'&&(wifi.rssi_dbm??-99)>=-68;
  setKpiTone('kpi-wifi',good?'good':'warn');
  text('doctor-wifi',`${wifi.band||''} CH ${wifi.channel||'-'}`);
  text('doctor-wifi-detail',`${wifi.width_mhz||'-'}MHz · ${wifi.rssi_dbm??'-'} dBm · SNR ${wifi.snr_db??'-'} dB`);
 }else{
  setKpiTone('kpi-wifi','good');text('doctor-wifi','有线 / 非 Wi-Fi');text('doctor-wifi-detail','未检测到无线网卡连接');
 }
 if(v6First){
  const good=v6First.loss_pct===0&&v6First.avg_ms<40;
  setKpiTone('kpi-v6',good?'good':'warn');
  text('doctor-v6',`${v6First.avg_ms} ms · ${v6First.loss_pct}%`);
  text('doctor-v6-detail',`阿里 DNSv6 · P95 ${v6First.p95_ms}ms`);
 }else{
  setKpiTone('kpi-v6','warn');text('doctor-v6','未测得');text('doctor-v6-detail','公网 IPv6 基准不可用');
 }
 badge.textContent=overallOk?'全链路健康':'发现波动';
 badge.className='pill '+(overallOk?'good':'warn');
 const box=$('doctor-findings');box.replaceChildren();
 const findings=[...(r.local?.summary_findings||[])];
 if(r.ps5Diagnose?.fault_attribution?.location){findings.unshift(`[PS5] ${r.ps5Diagnose.fault_attribution.location}：${r.ps5Diagnose.fault_attribution.explanation||''}`);}
 for(const item of findings){
  const row=document.createElement('div');
  const isWarn=item.includes('[警告]')||item.includes('抖动')||item.includes('丢包');
  const isBad=item.includes('[严重]')||item.includes('失败');
  row.className='finding-row '+(isBad?'bad':isWarn?'warn':'good');
  const dot=document.createElement('span');dot.className='finding-dot';
  const txt=document.createElement('span');txt.textContent=item.replace(/^\[(OK|警告|严重|PS5)\]\s*/,'');
  row.append(dot,txt);box.append(row);
 }
 text('doctor-state',`最近体检于 ${when(r.checkedAt,true)}`);
}
async function loadDoctorLatest(){
 if(!auth)return;
 try{const data=await api('/doctor/latest');if(auth)renderDoctor(data);}catch{}
}
$('doctor-run').onclick=async()=>{
 const btn=$('doctor-run');btn.disabled=true;btn.classList.add('loading');btn.querySelector('.btn-label').textContent='体检探测中…';
 const badge=$('doctor-badge');badge.textContent='体检中…';badge.className='pill warn';
 text('doctor-state','正在并发探测家里 Wi-Fi、网关第一跳、公网 IPv6 与 PS5 内网延迟（约 10–15 秒）…');
 try{const data=await api('/doctor/check',{});renderDoctor(data);toast('串流网络体检完成');}
 catch(e){badge.textContent='体检失败';badge.className='pill warn';text('doctor-state',e.message);toast(e.message);}
 finally{btn.disabled=false;btn.classList.remove('loading');btn.querySelector('.btn-label').textContent='一键体检 Wi-Fi 与 PS5';}
};
$('account-form').onsubmit=async e=>{
 e.preventDefault();const btn=e.submitter;btn.disabled=true;accessNotice('account-error','');accessNotice('account-message','正在保存账号设置…');
 try{
  const res=await api('/account',{currentPassword:$('account-current-pw').value,username:$('account-username').value.trim(),newPassword:$('account-new-pw').value});
  $('account-current-pw').value='';$('account-new-pw').value='';
  if(res.changed){text('player-name',res.username);accessNotice('account-message','账号设置已更新，其他设备需重新登录。');await refresh();}
  else{accessNotice('account-message','账号与密码未发生变化。');}
 }catch(err){accessNotice('account-message','');accessNotice('account-error',err.message);}
 finally{btn.disabled=false;}
};
