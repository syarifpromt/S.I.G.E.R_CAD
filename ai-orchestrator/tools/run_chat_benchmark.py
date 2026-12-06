"""Exercise the actual panel's HTTP/SSE chat workflow, without importing the engine.

Uses the same folder, chat, upload and streaming endpoints as ui/app.js. This tool
never creates geometry, injects reference answers, or calls the CAD executor itself.
"""
import argparse
import json
import time
import urllib.request
import uuid
from pathlib import Path

BASE='http://127.0.0.1:8765'


def request(path,payload=None):
    data=json.dumps(payload).encode() if payload is not None else None
    req=urllib.request.Request(BASE+path,data=data,headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=15) as response:
        return json.load(response)


def run(args):
    benchmark=Path(args.benchmark).resolve()
    source=benchmark/args.source
    out=benchmark/'user_runs'/args.run
    out.mkdir(parents=True,exist_ok=False)
    state=request('/api/state')
    if state.get('is_busy'):raise RuntimeError('Application is busy; do not interrupt another turn.')
    print('APP',json.dumps({k:state.get(k) for k in ('app_version','mcp_connected','tool_count') }),flush=True)
    request('/api/folder/set',{'folder':str(out)})
    chat=request('/api/chats',{'title':'Benchmark 1 — '+args.run,'tier':'medium'})
    fields={'chat_id':chat['id'],'message':'Buatkan model 3D lengkap dari gambar teknik ini.',
            'provider':'ninerouter','model':'cx/gpt-6-luna','tier':'medium','thinking_level':'medium'}
    boundary='siger-benchmark-'+uuid.uuid4().hex
    body=bytearray()
    for key,value in fields.items():
        body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="images"; filename="{source.name}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode())
    body.extend(source.read_bytes());body.extend(f'\r\n--{boundary}--\r\n'.encode())
    req=urllib.request.Request(BASE+'/api/chat/stream',data=bytes(body),
        headers={'Content-Type':f'multipart/form-data; boundary={boundary}'})
    events=[];started=time.monotonic();kind='message';data=[]
    with urllib.request.urlopen(req,timeout=120) as response:
        for raw in response:
            line=raw.decode('utf8').rstrip('\r\n')
            if line.startswith('event:'):kind=line[6:].strip()
            elif line.startswith('data:'):data.append(line[5:].strip())
            elif not line and data:
                payload=json.loads('\n'.join(data));data=[]
                event={'event':kind,'data':payload,'observed_seconds':round(time.monotonic()-started,3)}
                events.append(event)
                (out/'events.json').write_text(json.dumps(events,ensure_ascii=False,indent=2),encoding='utf8')
                if kind in ('status','model','error','done','phase_timing','native_source_verification','visual_verification'):
                    print(kind,json.dumps(payload,ensure_ascii=False)[:1400],flush=True)
                elif kind=='tool_end':
                    print('STEP',payload.get('tool'),'error='+str(payload.get('is_error')),flush=True)
    detail=request('/api/chats/'+chat['id'])
    result={'chat_id':chat['id'],'app_version':state.get('app_version'),
            'provider':'ninerouter','model':'cx/gpt-6-luna','reference_injected':False,
            'workflow':'application HTTP chat endpoints used by panel',
            'observed_duration_seconds':round(time.monotonic()-started,2),'events':events,'chat':detail}
    (out/'telemetry.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    done=next((e['data'] for e in reversed(events) if e['event']=='done'),{})
    print('RESULT',json.dumps({'chat_id':chat['id'],'status':done.get('status'),
        'seconds':result['observed_duration_seconds']},ensure_ascii=False),flush=True)
    return 0 if done.get('status')=='completed' else 1


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--benchmark',required=True)
    parser.add_argument('--source',default='source_drawing_13.jpg')
    parser.add_argument('--run',required=True)
    raise SystemExit(run(parser.parse_args()))
