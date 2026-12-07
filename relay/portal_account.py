#!/usr/bin/env python3
"""Local app helper. Credentials arrive on stdin, never process arguments."""
import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
from werkzeug.security import generate_password_hash

ROOT=Path.home()/'Library/Application Support/local.console-remote.ps5-portal'


def status(root=ROOT):
    data=json.loads((root/'config.json').read_bytes())
    return {'username':data['username'],'updatedAt':data.get('updatedAt'), 'configured':True}


def save(values,root=ROOT):
    if not isinstance(values,dict): raise ValueError('账号设置格式不正确。')
    username=values.get('username','').strip()
    password=values.get('password','')
    if not re.fullmatch(r'[A-Za-z0-9\u3400-\u9FFF._-]{3,32}',username):
        raise ValueError('账号需为 3–32 位中文、英文字母、数字、点、下划线或短横线。')
    if not isinstance(password,str) or (password and not 8<=len(password)<=128):
        raise ValueError('新密码需为 8–128 个字符；留空则保持原密码。')
    path=root/'config.json'
    with (root/'account.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        data=json.loads(path.read_bytes())
        if username==data['username'] and not password:
            return status(root)
        data['username']=username
        if password:data['password_hash']=generate_password_hash(password,method='scrypt')
        data['authVersion']=secrets.token_urlsafe(24)
        data['updatedAt']=dt.datetime.now(dt.timezone.utc).isoformat()
        fd,temp=tempfile.mkstemp(dir=root,prefix='.account-',suffix='.json')
        try:
            with os.fdopen(fd,'w') as output:
                json.dump(data,output,ensure_ascii=False);output.flush();os.fsync(output.fileno())
            os.chmod(temp,0o600);os.replace(temp,path)
        finally:
            if os.path.exists(temp):os.unlink(temp)
    return status(root)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('operation',choices=('status','save'))
    args=parser.parse_args()
    os.umask(0o077)
    try:
        if args.operation=='status':result=status()
        else:
            raw=sys.stdin.buffer.read(16385)
            if len(raw)>16384:raise ValueError('设置内容过长。')
            result=save(json.loads(raw))
        print(json.dumps(result,ensure_ascii=False))
    except (OSError,ValueError,KeyError,TypeError) as exc:
        print(str(exc) if isinstance(exc,ValueError) else '无法读取或保存网页账号，请检查本地网页服务安装。',file=sys.stderr)
        return 1
    return 0

if __name__=='__main__':sys.exit(main())
