"""Explicit local microphone/speaker experiment. No Jarvis dispatch or effects.
Requires sounddevice and selected local speech models in an isolated environment.
Raw speech and transcripts are not written to disk; reports contain measurements only.
"""
from __future__ import annotations
import argparse
import json
import math
import platform
import sys
from importlib.metadata import version
from pathlib import Path
from threading import Event, Thread
from jarvis.voice_input import RATE, capture
from jarvis.voice.voice_output import chunks_pcm, play
from voice_probe import words, edits, percentile, model_fingerprint

def summarize_live(rows):
    if not rows:
        raise ValueError('no device reports')
    keys=('command','model_sha256','device_index','platform','python','sounddevice','sedalib','mode','pause_s','cut_after_ms')
    identity=tuple(rows[0].get(k) for k in keys)
    if any(tuple(row.get(k) for k in keys)!=identity for row in rows):
        raise ValueError('mixed device/model configurations; summarize separately')
    if not rows[0].get('model_sha256') or rows[0].get('command') not in ('mic','speaker'):
        raise ValueError('model provenance or operation missing')
    result={'configuration':dict(zip(keys,identity)), 'samples':len(rows), 'status_counts':{}}
    for row in rows:
        status=row.get('status','missing')
        result['status_counts'][status]=result['status_counts'].get(status,0)+1
    for name in ('release_observed_to_final_ms','natural_endpoint_latency_ms','first_chunk_ms',
                 'first_device_handoff_ms','driver_abort_ms','physical_first_sound_ms','physical_silence_ms'):
        values=[row.get(name) for row in rows]
        measured=[v for v in values if type(v) in (int,float) and math.isfinite(v) and v>=0]
        result[name]={'measured':len(measured),'unmeasured':len(rows)-len(measured),
                      'p50':percentile(measured,.5),'p95':percentile(measured,.95)}
    exact=[r.get('exact') for r in rows if type(r.get('exact')) is bool]
    result['transcript_exact']={'correct':sum(exact),'measured':len(exact)}
    result['semantic_effect_acceptance']='not measured by this probe'
    return result


def prompt(text):
    print(text, file=sys.stderr, flush=True)
    return input()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='command', required=True)
    sub.add_parser('devices')
    a=sub.add_parser('summary');a.add_argument('reports',type=Path,nargs='+')
    m=sub.add_parser('mic'); m.add_argument('--model-dir',type=Path,required=True);m.add_argument('--device',type=int,required=True)
    m.add_argument('--mode',choices=['fast','balanced','accurate'],default='balanced');m.add_argument('--pause',type=float,default=.25)
    m.add_argument('--reference',help='optional nonprivate test sentence, not written to report')
    s=sub.add_parser('speaker');s.add_argument('--model-dir',type=Path,required=True);s.add_argument('--device',type=int,required=True)
    s.add_argument('--cut-after-ms',type=float);s.add_argument('--text',default='Merhaba, ben Jarvis. Sesimi test ediyorsun. Bu bir ses çıkışı denemesidir.')
    args=p.parse_args()
    if args.command=='summary':
        print(json.dumps(summarize_live([json.loads(p.read_text(encoding='utf-8-sig')) for p in args.reports]),ensure_ascii=False,indent=2));return 0
    import sounddevice as sd
    if args.command=='devices':
        print(sd.query_devices()); return 0
    if not args.model_dir.is_dir():
        p.error('verified local model directory required')
    report={'scope':'explicit physical-device experiment, no PC effects','platform':platform.platform(),
            'python':platform.python_version(),'sounddevice':version('sounddevice'),'sedalib':version('sedalib'),
            'device_index':args.device,'command':args.command,'model_sha256':model_fingerprint(args.model_dir)}
    if args.command=='mic':
        report.update(mode=args.mode,pause_s=args.pause)
        from sedalib import Recognizer
        if not math.isfinite(args.pause) or args.pause<=0: p.error('positive pause required')
        sd.check_input_settings(device=args.device,channels=1,dtype='int16',samplerate=RATE)
        rec=Recognizer(str(args.model_dir),mode=args.mode,endpoint_silence=args.pause,punctuate=False)
        prompt('Başlatmak için Enter. Ses kaydedilmeyecek.')
        stop=Event(); ready=Event(); results=[]; errors=[]
        def worker():
            try: results.append(capture(rec,sd,args.device,stop,ready=ready))
            except Exception as exc: errors.append(type(exc).__name__)
        th=Thread(target=worker,daemon=True);th.start()
        try:
            if ready.wait(timeout=5):
                prompt('Mikrofon hazır; konuş, bitirince Enter.')
            else:
                errors.append('capture_start_timeout')
        finally:
            stop.set(); th.join(timeout=35)
        if errors or not results:
            report.update(status='capture_failed',errors=errors or ['capture_not_stopped'])
        else:
            final, values=results[0];report.update(values)
            if args.reference is not None:
                a,b=words(args.reference),words(final.text if final else '')
                report.update(reference_words=len(a),edits=edits(a,b),exact=a==b)
            report['natural_endpoint_latency_ms']=None  # no independent annotation of acoustic speech end
    else:
        report['cut_after_ms']=args.cut_after_ms
        from sedalib import Synthesizer
        tts=Synthesizer(str(args.model_dir))
        sd.check_output_settings(device=args.device,channels=1,dtype='int16',samplerate=tts.sample_rate)
        prompt('Sentetik sesi hoparlörden çalmak için Enter.')
        report.update(play(sd,chunks_pcm(tts,args.text),tts.sample_rate,args.device,cut_after_ms=args.cut_after_ms))
        report['voice']='SEDA synthetic voice; Ahenk TTS (CC BY 4.0)'
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if report.get('status') in ('final','no_speech','device_completed','cut') else 1

if __name__=='__main__': raise SystemExit(main())
