"""Standalone validation for our exported catalog; also runs in GitHub Actions."""
import hashlib
import json
import re
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlparse

OWN_PREFIX='https://raw.githubusercontent.com/malinnary/FkCData/'

def ownership(data):
    references=set();origins={}
    for source in data.get('sources',[]):
        for sid,track in source.get('tracks',{}).items():
            origin=track.get('__fckCensor',{}).get('origin')
            if isinstance(origin,str):origins.setdefault(str(sid),[]).append(origin)
        for storage in source.get('tracksStorages',[]):
            template=storage.get('urlTemplate','')
            entries=[(str(e['id']),str(e['id'])) if isinstance(e,dict) else (str(e),str(e)) for e in storage.get('trackIds',[])]
            entries.extend((str(sid),v.get('url','') if isinstance(v,dict) else str(v)) for sid,v in storage.get('tracks',{}).items())
            for sid,raw in entries:
                raw=str(raw)
                url=raw if '://' in raw else template.replace('%%',raw)
                if url.startswith('raw.githubusercontent.com/'):url='https://'+url
                p=urlparse(url)
                parts=p.path.strip('/').split('/')
                if p.scheme=='https' and p.hostname=='raw.githubusercontent.com' and not p.username and parts[:2]==['malinnary','FkCData'] and parts[-2:]==['tracks',sid] and '..' not in parts:
                    references.add(sid)
    return references,origins

class ExternalIds(set):
    def __init__(self,*args):
        super().__init__(*args);self.owned_references=set();self.origins={}
    def include(self,data):
        self.update(upstream_ids(data));refs,origins=ownership(data);self.owned_references.update(refs)
        for sid,values in origins.items():self.origins.setdefault(sid,[]).extend(values)

UPSTREAMS=(
 'https://raw.githubusercontent.com/fcensor-data/FkCensorData/refs/heads/main/list_v2.json',
 'https://raw.githubusercontent.com/S4YN3X/FkCensorData/refs/heads/main/list_v2.json')


def extra_ids():
    return upstream_ids(json.loads(Path(__file__).with_name('extra_catalog.json').read_text(encoding='utf-8')))


def upstream_ids(data):
    result=set()
    sources=data.get('sources',[])
    if not sources:raise ValueError('Missing upstream sources')
    def add(value):
        value=str(value)
        if re.fullmatch(r'\d{1,20}',value):result.add(value)
    for source in sources:
        for value in source.get('tracks',{}):add(value)
        for storage in source.get('tracksStorages',[]):
            for value in storage.get('tracks',{}):add(value)
            for value in storage.get('trackIds',[]):add(value.get('id') if isinstance(value,dict) else value)
        for album in source.get('albums',{}).values():
            for volume in album.get('volumes',[]):
                for track in volume:
                    if isinstance(track,dict):add(track.get('id'))
    if not result:raise ValueError('Empty upstream catalog')
    return result


def fetch_upstreams():
    result=ExternalIds(extra_ids())
    for url in UPSTREAMS:
        with urlopen(Request(url,headers={'User-Agent':'FkCData-validator/1'}),timeout=45) as response:
            raw=response.read(16*1024**2+1)
        if len(raw)>16*1024**2:raise ValueError('Upstream exceeds limit')
        result.include(json.loads(raw))
    return result


def validate(root,external_ids):
    root=Path(root)
    manifest=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    data=json.loads((root/'list_v2.json').read_text(encoding='utf-8'))
    if len(data['sources'])!=1:raise ValueError('Expected one source')
    source=data['sources'][0]
    entries=source['tracksStorages'][0]['trackIds']
    ids=[str(entry['id']) for entry in entries]
    if len(ids)!=len(set(ids)) or set(ids)!=set(manifest) or set(ids)!=set(source['tracks']):
        raise ValueError('Duplicate IDs or inconsistent catalog')
    shared=set(ids)&set(external_ids)
    retained=getattr(external_ids,'owned_references',set())
    origins=getattr(external_ids,'origins',{})
    conflicts={sid for sid in shared if sid not in retained and not (
        manifest[sid].get('virtualId') and origins.get(sid) and all(origin==manifest[sid]['source'] for origin in origins[sid]))}
    if conflicts:raise ValueError('Track already exists in upstream catalogs')
    files={p.name for p in (root/'tracks').iterdir() if p.name!='.gitkeep'}
    if files!=set(ids):raise ValueError('Missing or unlisted audio')
    if not source['tracksStorages'][0]['urlTemplate'].startswith('https://') or not source['tracksStorages'][0]['urlTemplate'].endswith('/tracks/%%'):
        raise ValueError('Invalid audio URL template')
    for sid,entry in zip(ids,entries):
        if not re.fullmatch(r'\d{1,20}',sid):raise ValueError('Invalid original track ID')
        file=root/'tracks'/sid
        if file.is_symlink() or not file.is_file() or not 0<file.stat().st_size<=100*1024**2:
            raise ValueError('Invalid audio file')
        digest=hashlib.sha256(file.read_bytes()).hexdigest()
        if digest!=manifest[sid]['sha256'] or entry.get('v')!=digest[:16]:raise ValueError('Audio checksum mismatch')
        if not isinstance(entry['durationMs'],int) or entry['durationMs']<0:raise ValueError('Invalid duration')
        if not manifest[sid].get('approvedAt'):raise ValueError('Missing approval')
        cover=source['tracks'][sid].get('coverUri')
        if cover and (not cover.startswith('https://') or not cover.endswith('/covers/'+sid+'.jpg') or not (root/'covers'/(sid+'.jpg')).is_file()):
            raise ValueError('Missing cover')
    for aid,album in source.get('albums',{}).items():
        order=[str(t['id']) for volume in album.get('volumes',[]) for t in volume]
        missing=set(order)-set(ids)
        declared=set(album.get('__fckCensor',{}).get('unrestored',[]))
        partial=album.get('__fckCensor',{}).get('allowPartial') is True
        if not order or len(order)!=len(set(order)) or missing and (not partial or missing!=declared) or not set(order)&set(ids):
            raise ValueError('Restored album has missing or duplicate audio')
        for volume in album.get('volumes',[]):
            for track in volume:
                if str(track['id']) in missing and (not re.fullmatch(r'\d{1,20}',str(track['id'])) or int(track['id'])<500000000000000 or track.get('available') is not False or not track.get('title') or not track.get('__fckCensor',{}).get('unrestored') or not track.get('__fckCensor',{}).get('virtual')):
                    raise ValueError('Unrestored track must be an explicit unavailable placeholder')
        for tid in order:
            if tid in missing:continue
            if manifest[tid].get('albumId')!=aid or not manifest[tid].get('virtualId'):
                raise ValueError('Missing restored track provenance')
        artists=album.get('artists',[])
        if not artists or any(str(a['id']) not in source.get('artists',{}) for a in artists):
            raise ValueError('Missing restored artist')
        cover=album.get('coverUri','')
        if not cover.startswith('https://') or not (root/'covers'/cover.rsplit('/',1)[-1]).is_file():
            raise ValueError('Missing restored album cover')
    for artist,insertions in source.get('artistsInsertions',{}).items():
        if artist not in source.get('artists',{}):raise ValueError('Missing insertion artist')
        for kind,items in insertions.items():
            if kind not in ('albums','tracks'):raise ValueError('Invalid insertion kind')
            if any(str(item['releaseId']) not in source.get(kind,{}) for item in items):
                raise ValueError('Dangling restored insertion')
    for artist in source.get('artists',{}).values():
        if any(str(tid) not in source['tracks'] for tid in artist.get('__fckCensor',{}).get('popular',[])):
            raise ValueError('Missing popular track')
    return len(ids)


if __name__=='__main__':
    import sys
    print('Validated tracks:',validate(sys.argv[1] if len(sys.argv)>1 else '.',fetch_upstreams()))
