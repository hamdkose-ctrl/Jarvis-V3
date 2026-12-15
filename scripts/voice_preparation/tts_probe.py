"""TTS file-generation experiment, not playback or physical-device acceptance."""
from __future__ import annotations
import argparse
import json
import platform
import statistics
import time
import wave
from importlib.metadata import version
from pathlib import Path
from voice_probe import percentile


def run(args):
    import numpy as np
    texts = json.loads(args.texts.read_text(encoding='utf-8'))
    if not isinstance(texts,list) or not texts or any(not isinstance(t,str) or not t.strip() for t in texts):
        raise ValueError('expected a nonempty JSON list of nonempty strings')
    if args.wav_dir:
        args.wav_dir.mkdir(parents=True, exist_ok=True)
        if any((args.wav_dir/f'{args.engine}-{i+1:03d}.wav').exists() for i in range(len(texts))):
            raise FileExistsError('output WAV already exists; choose another directory')
    start=time.perf_counter()
    if args.engine=='seda':
        from sedalib import Synthesizer
        if args.model_dir is None or not args.model_dir.is_dir():
            raise ValueError('SEDA requires a verified local model directory')
        tts=Synthesizer(str(args.model_dir))
        pkg=version('sedalib')
        identity='local SEDA model; verify revision and hashes separately'
    else:
        from antalia_mini import Antalia
        tts=Antalia(device='cpu')
        pkg=version('antalia-mini')
        identity='Antalia package default; verify weight hashes separately'
    load_ms=(time.perf_counter()-start)*1000
    rows=[]
    for i,text in enumerate(texts,1):
        begin=time.perf_counter()
        first_ms=None
        count=0
        chunks=[]
        for chunk in tts.stream(text):
            data=np.asarray(chunk,dtype=np.float32)
            if data.ndim!=1 or not np.isfinite(data).all():
                raise ValueError('invalid mono audio chunk')
            if not data.size:
                continue
            if first_ms is None:
                first_ms=(time.perf_counter()-begin)*1000
            count+=data.size
            if args.wav_dir:
                chunks.append(data.copy())
        wall_ms=(time.perf_counter()-begin)*1000
        if not count or tts.sample_rate<=0:
            raise ValueError('no valid audio output')
        duration=count/tts.sample_rate
        if args.wav_dir:
            dest=args.wav_dir/f'{args.engine}-{i:03d}.wav'
            pcm=(np.clip(np.concatenate(chunks),-1,1)*32767).astype('<i2')
            with dest.open('xb') as out, wave.open(out,'wb') as wav:
                wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(tts.sample_rate)
                wav.writeframes(pcm.tobytes())
        rows.append({'id':i,'first_nonempty_chunk_ms':first_ms,'generation_ms':wall_ms,
                     'audio_seconds':duration,'rtf':wall_ms/1000/duration})
    lat=[r['first_nonempty_chunk_ms'] for r in rows]
    print(json.dumps({'scope':'TTS generation only','engine':args.engine,'identity':identity,
          'package_version':pkg,'sample_rate':tts.sample_rate,'python':platform.python_version(),
          'platform':platform.platform(),'initialization_ms':load_ms,
          'first_chunk_p50_ms':statistics.median(lat),'first_chunk_p95_ms':percentile(lat,.95),
          'samples':rows,'not_measured':['first audible sound','playback','barge-in','human intelligibility','CPU/RAM']},indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('texts',type=Path)
    p.add_argument('--engine',choices=['seda','antalia'],required=True)
    p.add_argument('--model-dir',type=Path)
    p.add_argument('--wav-dir',type=Path,help='optional local WAV samples for listening; does not play audio')
    run(p.parse_args())
