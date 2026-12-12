"""Populate Arduino CLI's package cache from the upstream Board Manager release assets.
GitHub's API asset endpoint is also usable on networks that reset github.com downloads.
Only files selected by the versioned index and matching its SHA-256 enter the cache.
"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from time import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

VERSION='6.5.0'
REPO='earlephilhower/arduino-pico'
INDEX='package_rp2040_index.json'
API='https://api.github.com/repos/'


def github(url, binary=False):
    headers={'User-Agent':'ArmStudio-toolchain', 'Accept':'application/octet-stream' if binary else 'application/vnd.github+json'}
    return urlopen(Request(url,headers=headers),timeout=45)


def release(repo,tag):
    with github(f'{API}{repo}/releases/tags/{tag}') as response:
        return {item['name']: item for item in json.load(response)['assets']}


def digest(path):
    with path.open('rb') as f:
        h=sha256()
        for block in iter(lambda:f.read(2**20), b''):
            h.update(block)
    return h.hexdigest()


def download_large(asset, temp):
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self,*args):
            return None
    req=Request(asset['url']+'?armstudio='+str(int(time())),headers={'Accept':'application/octet-stream','User-Agent':'ArmStudio'})
    try:
        with build_opener(NoRedirect()).open(req,timeout=30):
            raise ValueError('Expected a GitHub asset redirect')
    except HTTPError as exc:
        if exc.code not in (301,302,303,307,308):
            raise
        url=exc.headers['Location']
        exc.close()
    size=asset['size']
    chunk=4*1024**2
    def part(start):
        end=min(start+chunk,size)-1
        for attempt in range(3):
            try:
                request=Request(url+'&slice='+str(start),headers={'Range':f'bytes={start}-{end}'})
                with urlopen(request,timeout=35) as resp:
                    if resp.headers.get('Content-Range')!=f'bytes {start}-{end}/{size}':
                        raise ValueError('Wrong HTTP range')
                    data=resp.read(end-start+2)
                if len(data)!=end-start+1:
                    raise ValueError('Incomplete HTTP range')
                with temp.open('r+b') as out:
                    out.seek(start)
                    out.write(data)
                return
            except (OSError,ValueError):
                if attempt==2:
                    raise
    with temp.open('wb') as out:
        out.truncate(size)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(part,range(0,size,chunk)):
            pass


def fetch(asset, path, expected):
    if path.is_file() and digest(path)==expected:
        print('Verified cache:',path.name,flush=True)
        return
    print('Downloading',path.name,asset['size'],'bytes',flush=True)
    err=None
    # setup-firmware serializes installers. A cancelled download reuses this staging path.
    pending=path.parent/'.armstudio-pending'
    pending.mkdir(exist_ok=True)
    temp=pending/(path.name+'.partial')
    try:
        for url in (asset['url'],asset['browser_download_url']):
            try:
                if asset['size']>16*1024**2 and url==asset['url']:
                    download_large(asset,temp)
                else:
                    with github(url,binary=True) as resp, temp.open('wb') as out:
                        for block in iter(lambda:resp.read(2**20),b''):
                            out.write(block)
                if temp.stat().st_size!=asset['size'] or digest(temp)!=expected:
                    raise ValueError('Release asset integrity mismatch')
                os.replace(temp,path)
                print('Verified',path.name,expected,flush=True)
                return
            except (OSError,ValueError) as exc:
                err=exc
                print('Download failed:',url,exc,flush=True)
        raise RuntimeError(f'{path.name}: {err}')
    finally:
        temp.unlink(missing_ok=True)


def prepare(cli):
    def setting(key):
        return subprocess.check_output([cli,'config','get',key],encoding='utf8').strip().strip('"')
    data=Path(setting('directories.data')).resolve()
    downloads=Path(setting('directories.downloads') or data/'staging').resolve()/'packages'
    data.mkdir(parents=True,exist_ok=True)
    downloads.mkdir(parents=True,exist_ok=True)
    index=release(REPO,'global')[INDEX]
    expected=index['digest'].split(':')[-1]
    fetch(index,data/INDEX,expected)
    package=json.loads((data/INDEX).read_bytes())['packages'][0]
    core=next(p for p in package['platforms'] if p['version']==VERSION)
    assets=[core]
    for need in core['toolsDependencies']:
        tool=next(t for t in package['tools'] if t['name']==need['name'] and t['version']==need['version'])
        systems={s['host']:s for s in tool['systems']}
        assets.append(systems.get('x86_64-mingw32') or systems['i686-mingw32'])
    lookup={}
    jobs=[]
    for record in assets:
        # Accept only declared release files from the core maintainer.
        parts=record['url'].split('/')
        if len(parts)!=9 or parts[:4]!=['https:','','github.com','earlephilhower'] or parts[5:7]!=['releases','download']:
            raise ValueError('Unexpected upstream URL: '+record['url'])
        key=('/'.join(parts[3:5]),parts[7])
        if key not in lookup:
            lookup[key]=release(*key)
        asset=lookup[key][parts[-1]]
        name=record['archiveFileName']
        if Path(name).name!=name:
            raise ValueError(name)
        jobs.append((asset,downloads/name,record['checksum'].split(':')[-1].lower()))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=[pool.submit(fetch,*job) for job in jobs]
        for future in results:
            future.result()


if __name__=='__main__':
    prepare(sys.argv[1])

