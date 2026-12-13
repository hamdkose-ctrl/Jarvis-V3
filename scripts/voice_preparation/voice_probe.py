"""Offline preparation probe. Not a Jarvis runtime or Windows acceptance test."""
from __future__ import annotations
import argparse
import hashlib
import json
import math
import platform
import statistics
import time
import unicodedata
import wave
from pathlib import Path
from importlib.metadata import version


def words(text):
    text = unicodedata.normalize('NFC', text).replace('I', 'ı').replace('İ', 'i').lower()
    text = text.replace("'", '').replace('’', '')
    return ''.join(c if c.isalnum() else ' ' for c in text).split()


def edits(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        next_row = [i]
        for j, y in enumerate(b, 1):
            next_row.append(min(row[j]+1, next_row[-1]+1, row[j-1]+(x != y)))
        row = next_row
    return row[-1]


def percentile(xs, p):
    return sorted(xs)[math.ceil(len(xs)*p)-1] if xs else None


def read_manifest(path):
    rows = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(rows, list) or not rows:
        raise ValueError('empty or invalid manifest')
    ids = set()
    for r in rows:
        if not isinstance(r['id'], str) or not r['id'] or r['id'] in ids:
            raise ValueError('invalid or duplicate ID')
        ids.add(r['id'])
        if not isinstance(r['reference'], str) or type(r['critical']) is not bool:
            raise ValueError('invalid reference or critical flag')
        if not isinstance(r['condition'], str) or not r['condition']:
            raise ValueError('missing condition')
        if r['critical'] and not words(r['reference']):
            raise ValueError('critical sample cannot be silence')
        wav = path.parent / r['wav']
        with wave.open(str(wav), 'rb') as f:
            if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, 16000):
                raise ValueError('all WAVs must be mono PCM16 16 kHz')
            duration = f.getnframes()/16000
        if duration <= 0:
            raise ValueError('empty WAV')
        end = r.get('speech_end_s')
        if words(r['reference']):
            if type(end) not in (int,float) or not 0 < end <= duration - 1:
                raise ValueError('speech_end_s requires annotation and >=1 second recorded tail')
        elif end is not None:
            raise ValueError('silence sample cannot have speech_end_s')
    return rows


def measure_seda(rec, path, speech_end):
    from sedalib import read_wav
    samples, rate = read_wav(str(path))
    stream = rec.stream()
    finals = []
    endpoints = []
    chunk_size = rate//20  # 50 ms replay blocks; not a microphone driver.
    start = time.perf_counter()
    for i in range(0, len(samples), chunk_size):
        block = samples[i:i+chunk_size]
        audio_offset = (i+len(block))/rate
        deadline = start + audio_offset
        time.sleep(max(0, deadline-time.perf_counter()))
        stream.accept(block, sample_rate=rate)
        if stream.is_endpoint:
            text = stream.end_utterance()
            endpoints.append((audio_offset, time.perf_counter()-start, bool(text.strip())))
            if text.strip():
                finals.append(text)
    tail = stream.finish()
    forced = bool(tail.strip())
    if forced:
        finals.append(tail)
    # A forced EOF final is not natural endpoint latency. Split utterances are failures
    # of single-utterance endpointing; do not silently score them as fast successes.
    natural_ms = None
    # A slow decoder's wall clock can be beyond the annotated speech end even
    # when it has only consumed an early portion of the utterance. Count empty
    # endpoint events too: an extra segmentation is not a single final.
    if speech_end is not None and len(endpoints)==1 and not forced:
        offset, elapsed, nonempty = endpoints[0]
        if nonempty and offset >= speech_end and elapsed >= speech_end:
            natural_ms = (elapsed-speech_end)*1000
    return ' '.join(finals), natural_ms, len(endpoints), forced


def summarize(rows):
    spoken = [r for r in rows if r['reference_words']]
    silent = [r for r in rows if not r['reference_words']]
    critical = [r for r in rows if r['critical']]
    latency = [r['endpoint_ms'] for r in spoken if r['endpoint_ms'] is not None]
    n = sum(r['reference_words'] for r in spoken)
    return {'samples':len(rows), 'spoken_samples':len(spoken),
            'wer_percent':100*sum(r['edits'] for r in spoken)/n if n else None,
            'critical_exact_transcript':sum(r['exact'] for r in critical),
            'critical_samples':len(critical),
            'silent_false_transcripts':sum(not r['exact'] for r in silent),
            'silent_samples':len(silent),
            'natural_endpoint_measured':len(latency),
            'endpoint_p50_ms':statistics.median(latency) if latency else None,
            'endpoint_p95_ms':percentile(latency,.95),
            'endpoint_unmeasured':len(spoken)-len(latency)}


def model_fingerprint(directory):
    """Hash file names and bytes in the explicitly selected local model directory."""
    root=Path(directory)
    files=sorted(p for p in root.rglob('*') if p.is_file())
    if not files:
        raise ValueError('empty local model directory')
    combined=hashlib.sha256()
    for p in files:
        name=p.relative_to(root).as_posix().encode('utf-8')
        with p.open('rb') as f:
            digest=hashlib.file_digest(f,'sha256').digest()
        combined.update(len(name).to_bytes(8,'big')+name+digest)
    return combined.hexdigest()



def kulak_padding(length, hop=160, multiple=8):
    frames=(length+hop//2)//hop
    target=((frames+multiple-1)//multiple)*multiple
    return max(0,hop*target-hop//2-length)


def load_kulak(directory, decoder):
    import sherpa_onnx
    root=directory/('sherpa-onnx-'+decoder)
    filenames=('encoder.int8.onnx','decoder.int8.onnx','joiner.int8.onnx','tokens.txt') if decoder=='tdt' else ('model.int8.onnx','tokens.txt')
    if not all((root/f).is_file() for f in filenames):
        raise ValueError('missing local ufakzeka decoder files')
    opts=dict(tokens=str(root/'tokens.txt'),sample_rate=16000,feature_dim=80,decoding_method='greedy_search',num_threads=1)
    if decoder=='tdt':
        return sherpa_onnx.OfflineRecognizer.from_transducer(encoder=str(root/filenames[0]),decoder=str(root/filenames[1]),joiner=str(root/filenames[2]),model_type='nemo_transducer',**opts)
    return sherpa_onnx.OfflineRecognizer.from_nemo_ctc(model=str(root/filenames[0]),**opts)


def measure_kulak(recognizer,path,decoder):
    import numpy as np
    with wave.open(str(path),'rb') as f:
        if (f.getnchannels(),f.getsampwidth(),f.getframerate())!=(1,2,16000):
            raise ValueError('expected mono PCM16 16 kHz')
        data=np.frombuffer(f.readframes(f.getnframes()),dtype='<i2').astype(np.float32)
    # The model card specifies gain 8 without clipping, only for these exports.
    data *= np.float32(8/32768)
    if decoder=='ctc':
        data=np.pad(data,(0,kulak_padding(len(data))))
    stream=recognizer.create_stream()
    stream.accept_waveform(16000,data)
    recognizer.decode_stream(stream)
    return stream.result.text


def stt(args):
    rows = read_manifest(args.manifest)
    fingerprint = None
    start = time.perf_counter()
    if args.engine == 'seda':
        from sedalib import Recognizer
        if not args.revision:
            raise ValueError('SEDA requires explicit model commit revision')
        rec = Recognizer.from_pretrained(args.model, revision=args.revision,
            mode=args.mode, endpoint_silence=args.pause, num_threads=1, punctuate=False)
        pkg = version('sedalib')
    elif args.engine=='kulak':
        rec=load_kulak(args.model_dir,args.decoder)
        fingerprint=model_fingerprint(args.model_dir/('sherpa-onnx-'+args.decoder))
        pkg=version('sherpa-onnx')
    else:
        import mihu_stt
        # Package baseline; default model weights are resolved by the installed package.
        pkg = version('turkish-stt')
    load_ms = (time.perf_counter()-start)*1000
    results = []
    for r in rows:
        path = args.manifest.parent/r['wav']
        t = time.perf_counter()
        if args.engine == 'seda':
            text, latency, count, forced = measure_seda(rec,path,r.get('speech_end_s'))
        elif args.engine=='kulak':
            text=measure_kulak(rec,path,args.decoder)
            latency,count,forced=None,None,None
        else:
            text = mihu_stt.transcribe(str(path), itn=False)
            latency, count, forced = None, None, None
        wall_ms = (time.perf_counter()-t)*1000
        a,b = words(r['reference']),words(text)
        results.append({'id':r['id'],'condition':r['condition'],'critical':r['critical'],
                        'reference_words':len(a),'edits':edits(a,b),'exact':a==b,
                        'endpoint_ms':latency,'natural_endpoint_events':count,'forced_eof':forced,
                        'wall_ms':wall_ms})
    report = {'scope':'paced WAV replay' if args.engine=='seda' else 'offline file baseline',
              'engine':args.engine,'model':args.model if args.engine=='seda' else ('ufakai/ufakzeka-kulak '+args.decoder if args.engine=='kulak' else 'package default (unverified revision)'),
              'model_sha256':fingerprint,
              'revision':args.revision if args.engine=='seda' else None,'package_version':pkg,
              'python':platform.python_version(),'platform':platform.platform(),
              'mode':args.mode if args.engine=='seda' else None,
              'endpoint_silence_s':args.pause if args.engine=='seda' else None,
              'initialization_ms':load_ms,'summary':summarize(results),'samples':results,
              'not_measured':['physical microphone','semantic intent/PC effect','CPU/RAM','barge-in']}
    print(json.dumps(report,ensure_ascii=False,indent=2))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('manifest',type=Path)
    p.add_argument('--engine',choices=['seda','mihu','kulak'],default='seda')
    p.add_argument('--model',choices=['atasoglu/seda-v0.2','atasoglu/seda-v0.2-tiny'],default='atasoglu/seda-v0.2')
    p.add_argument('--model-dir',type=Path,help='verified local ufakzeka model root')
    p.add_argument('--decoder',choices=['tdt','ctc'],default='tdt')
    p.add_argument('--revision',help='exact Hugging Face commit, not main')
    p.add_argument('--mode',choices=['fast','balanced','accurate'],default='balanced')
    p.add_argument('--pause',type=float,default=.25)
    args=p.parse_args()
    if args.engine=='seda' and (not args.revision or len(args.revision)!=40 or any(c not in '0123456789abcdef' for c in args.revision)):
        p.error('provide the exact 40-character model commit with --revision')
    if args.engine=='kulak' and (args.model_dir is None or not args.model_dir.is_dir()):
        p.error('kulak needs a verified local model directory')
    if not math.isfinite(args.pause) or not .1<=args.pause<=2:
        p.error('pause must be within 0.1–2 seconds')
    stt(args)

if __name__=='__main__':
    main()
