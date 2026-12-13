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
import time
from array import array
from importlib.metadata import version
from pathlib import Path
from threading import Event, Thread
from voice_contract_candidate import CaptureGate, PlaybackBuffer, Offer
from voice_probe import words, edits, percentile, model_fingerprint
from uuid import uuid4

RATE = 16000
BLOCK = 320  # 20ms requested; actual device latency is reported separately


def pcm_to_float(data):
    values = array('h')
    values.frombytes(bytes(data))
    if sys.byteorder != 'little':
        values.byteswap()
    return [v / 32768 for v in values]


def capture(recognizer, sd, device, stop, *, max_seconds=30, ready=None, clock=time.perf_counter):
    """User-opened, user-released capture; no partials, no overflow final.
    Blocking device read runs on a worker, not a GUI or asyncio thread.
    """
    gate = CaptureGate()
    token = gate.begin('local-experiment', uuid4().hex)
    decoder = recognizer.stream()
    frames = 0
    parts = []
    release_seen = None
    started = clock()
    try:
        with sd.RawInputStream(device=device, samplerate=RATE, blocksize=BLOCK,
                               channels=1, dtype='int16', latency='low') as stream:
            latency_ms = stream.latency * 1000
            started = clock()
            if ready is not None:
                ready.set()
            while not stop.is_set():
                if clock() - started >= max_seconds:
                    raise TimeoutError('capture deadline')
                data, overflow = stream.read(BLOCK)
                if overflow:
                    raise RuntimeError('input overflow')
                if stop.is_set():
                    # Finish the already-started read; never start another block.
                    # Up to one block can straddle release in this blocking probe.
                    release_seen = clock()
                samples = pcm_to_float(data)
                if len(samples) != BLOCK:
                    raise RuntimeError('incomplete microphone block')
                frames += len(samples)
                decoder.accept(samples, sample_rate=RATE)
                if decoder.is_endpoint:
                    part = decoder.end_utterance().strip()
                    if part:
                        parts.append(part)
            if release_seen is None:
                release_seen = clock()
        if not frames:
            gate.invalidate(token)
            return None, {'status':'empty_capture','frames':0,'release_observed_to_final_ms':None}
        gate.release(token)
        tail = decoder.finish().strip()
        if tail:
            parts.append(tail)
        final = gate.final(token, ' '.join(parts))
        return final, {'status':'final' if final else 'no_speech', 'frames':frames,
                       'device_latency_ms':latency_ms,
                       'release_observed_to_final_ms':(clock()-release_seen)*1000,
                       'natural_segments':len(parts)-bool(tail)}
    except BaseException:
        gate.invalidate(token)
        raise


def chunks_pcm(tts, text):
    import numpy as np
    for chunk in tts.stream(text):
        data = np.asarray(chunk, dtype=np.float32)
        if data.ndim != 1 or not np.isfinite(data).all():
            raise ValueError('invalid TTS audio')
        if data.size:
            yield (np.clip(data,-1,1)*32767).astype('<i2').tobytes()


EXPERIMENT_VOICE = 'experiment-selected-voice'


def play(sd, pcm_chunks, rate, device, *, cut_after_ms=None, interrupt_at=None,
         playback=None, timeout=30, clock=time.perf_counter):
    """One explicit device stream and voice generation. Abort only that stream.
    Driver-abort return is not evidence of physical acoustic silence.
    """
    if cut_after_ms is not None and (not math.isfinite(cut_after_ms) or cut_after_ms <= 0):
        raise ValueError('cut time must be positive')
    metrics = {'first_chunk_ms':None,'first_device_handoff_ms':None,
               'driver_abort_ms':None,'output_underflows':0,'handed_frames':0,
               'physical_silence_ms':None,'physical_first_sound_ms':None,
               'interrupt_to_driver_abort_ms':None}
    buf = PlaybackBuffer(EXPERIMENT_VOICE, rate) if playback is None else playback
    if buf.sample_rate != rate:
        raise ValueError('playback sample rate mismatch')
    token = buf.begin(uuid4().hex, EXPERIMENT_VOICE)
    if token is None:
        return dict(metrics, status='muted', producer_stopped=True, errors=[])
    done, stop, producer_done, drained = Event(), Event(), Event(), Event()
    errors = []
    started = clock()

    def produce():
        try:
            for pcm in pcm_chunks:
                if stop.is_set():
                    break
                if type(pcm) is not bytes or not pcm or len(pcm)%2:
                    raise ValueError('invalid PCM16 block')
                if metrics['first_chunk_ms'] is None:
                    metrics['first_chunk_ms'] = (clock()-started)*1000
                for i in range(0,len(pcm),buf.capacity):
                    while not stop.is_set():
                        result = buf.offer(token, pcm[i:i+buf.capacity])
                        if result is Offer.STALE:
                            return
                        if result is Offer.ACCEPTED:
                            break
                        stop.wait(.005)
                    if stop.is_set():
                        return
            if not stop.is_set():
                buf.finish(token)
        except Exception as exc:
            errors.append(type(exc).__name__)
            buf.stop(token)
        finally:
            producer_done.set()

    def callback(outdata, frames, timing, status):
        try:
            if status.output_underflow:
                metrics['output_underflows'] += 1
            data, count = buf.render_for(token, frames)
            outdata[:] = data
            if count:
                if metrics['first_device_handoff_ms'] is None:
                    metrics['first_device_handoff_ms'] = (clock()-started)*1000
                metrics['handed_frames'] += count//2
        except Exception as exc:
            errors.append(type(exc).__name__)
            raise
        if buf.active is not token:
            drained.set()
            raise sd.CallbackStop

    thread = Thread(target=produce, daemon=True)
    outcome = 'device_completed'
    try:
        with sd.RawOutputStream(device=device, samplerate=rate, channels=1,
                                dtype='int16', blocksize=max(1,rate//50), latency='low',
                                callback=callback, finished_callback=done.set) as stream:
            metrics['device_latency_ms'] = stream.latency*1000
            thread.start()
            while not done.wait(.005):
                elapsed = (clock()-started)*1000
                first = metrics['first_device_handoff_ms']
                signal = interrupt_at() if interrupt_at is not None else None
                cut_due = cut_after_ms is not None and first is not None and elapsed-first>=cut_after_ms
                if errors or elapsed >= timeout*1000 or signal is not None or cut_due:
                    outcome = 'producer_error' if errors else ('timeout' if elapsed>=timeout*1000 else 'cut')
                    cut = clock()
                    stop.set(); buf.stop(token); stream.abort()
                    metrics['driver_abort_ms'] = (clock()-cut)*1000
                    if signal is not None and outcome == 'cut':
                        metrics['interrupt_to_driver_abort_ms'] = (clock()-signal)*1000
                    break
    finally:
        stop.set(); buf.stop(token)
        if thread.ident is not None:
            thread.join(timeout=2)
    if outcome == 'device_completed':
        if thread.is_alive():
            outcome = 'producer_not_stopped'
        elif errors:
            outcome = 'producer_error'
        elif not drained.is_set():
            outcome = 'device_stopped_unexpectedly'
        elif metrics['handed_frames']==0:
            outcome = 'no_audio'
        elif cut_after_ms is not None or interrupt_at is not None:
            outcome = 'cut_not_exercised'
    elif outcome == 'cut' and (thread.is_alive() or errors):
        # A driver abort alone is not a successful cut if the producer failed.
        outcome = 'producer_not_stopped' if thread.is_alive() else 'producer_error'
    metrics.update(status=outcome,producer_stopped=producer_done.is_set(),errors=errors)
    return metrics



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
