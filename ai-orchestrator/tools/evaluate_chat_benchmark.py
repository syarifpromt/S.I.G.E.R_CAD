"""Inspect a completed application's model against a separate engineering reference.

Calls only the app's read/inspection endpoint; it never repairs or constructs geometry.
"""
import argparse
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from siger_v5.tapered_bracket import verify_native_tapered_bracket


def evaluate(args):
    benchmark=Path(args.benchmark).resolve();out=benchmark/'user_runs'/args.run
    reference=json.loads((benchmark/'reference.json').read_text(encoding='utf8'))
    telemetry=json.loads((out/'telemetry.json').read_text(encoding='utf8'));events=telemetry['events']
    done=next(e['data'] for e in reversed(events) if e['event']=='done')
    checkpoint=next(e['data'] for e in reversed(events) if e['event']=='v5_checkpoint')
    req=urllib.request.Request('http://127.0.0.1:8765/api/cad/inspect',
        data=json.dumps({'doc':checkpoint['doc_handle']}).encode(),
        headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=90) as response:inspection=json.load(response)
    (out/'live-inspection.json').write_text(json.dumps(inspection,ensure_ascii=False,indent=2),encoding='utf8')
    info=inspection['model_info'];face_result=inspection['faces']
    info_source='native_model_info'
    # Older app wrappers pass unsupported model_info arguments. The live body
    # list still supplies volume and bounds; it is inspection telemetry, not geometry.
    if 'volumeMm3' not in info:
        listing=inspection.get('bodies',{});bodies=listing.get('bodies',[])
        info={'doc':listing.get('doc'),'bodies':bodies,'volumeMm3':sum(b.get('volumeMm3',0) for b in bodies),
              'box':bodies[0].get('box',{}) if len(bodies)==1 else {}}
        info_source='live_native_body_list (old inspection wrapper model_info argument error)'
    target_doc=next((d for d in inspection.get('docs',{}).get('documents',[])
        if d.get('handle')==checkpoint['doc_handle'] or d.get('title')==checkpoint['doc_handle']),{})
    same_doc=(target_doc.get('title')==info.get('doc') and bool(target_doc.get('path'))
        and Path(target_doc['path']).resolve()==Path(done.get('saved_part',{}).get('path','')).resolve())
    ledger=next(e['data'] for e in reversed(events) if e['event']=='blueprint_ledger_ready')
    actual=ledger.get(reference['family'],{})
    source_issues=[]
    for k,want in reference['parameters'].items():
        got=actual.get(k)
        if (got is not want if type(want) is bool else type(got) not in (int,float) or abs(got-want)>.001):
            source_issues.append(f'{k}: expected {want}, read {got}')
    native_issues=verify_native_tapered_bracket(reference['parameters'],info,face_result)
    if inspection.get('model_check',{}).get('valid') is not True:
        native_issues.append('Live native model_check has not passed.')
    if not same_doc:native_issues.append('Inspected document does not match this application run.')
    expected=reference['expected_native']
    if abs(info.get('volumeMm3',0)-expected['volume_mm3'])>expected['volume_tolerance_mm3']:
        native_issues.append('Volume differs from independently constructed engineering reference.')
    for key,refkey in (('min','box_min_mm'),('max','box_max_mm')):
        values=info.get('box',{}).get(key,[])
        if len(values)!=3 or any(abs(a-b)>expected['dimension_tolerance_mm'] for a,b in zip(values,expected[refkey])):
            native_issues.append('Independent envelope '+key+' mismatch.')
    passed=done.get('status')=='completed' and done.get('save_verified') is True and not source_issues and not native_issues
    result={'passed':passed,'workflow':telemetry['workflow'],'chat_id':telemetry['chat_id'],
        'pipeline_revision':next(e['data'] for e in events if e['event']=='engine_selected'),
        'reference_injected_into_generation':False,'source_issues':source_issues,'native_issues':native_issues,
        'model_info':info,'model_info_source':info_source,'model_check':inspection['model_check'], 'source_datum_measurement':ledger.get('height_datum_audit'),
        'duration_seconds':done.get('total_duration_seconds'),'modeling_seconds':done.get('modeling_duration_seconds'),
        'user_observed_seconds':telemetry['observed_duration_seconds'],
        'llm_calls':done.get('iterations'),'tools_called':done.get('tools_called'),
        'renders':{p.stem:str(p) for p in out.glob('render_*.png')},'saved_part':done.get('saved_part')}
    (out/'evaluation.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({k:result[k] for k in ('passed','source_issues','native_issues','duration_seconds','modeling_seconds','llm_calls')},ensure_ascii=False))
    return 0 if passed else 1


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--benchmark',required=True);p.add_argument('--run',required=True)
    raise SystemExit(evaluate(p.parse_args()))
