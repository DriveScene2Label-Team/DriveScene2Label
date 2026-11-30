"""Plot and summarize a TensorRT batch run. Supply its trt output directory."""
import csv,json,sys,statistics
from datetime import datetime,timezone,timedelta
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
root=Path(sys.argv[1])
graphs=root/'graphs'
graphs.mkdir(exist_ok=True)
runs=[json.loads(s) for s in (root/'runs.jsonl').read_text().splitlines()]
quality=json.loads((root/'quality.json').read_text())
stages=json.loads((root/'stages.json').read_text())
stage_log_starts=json.loads((root/'stage-log-starts.json').read_text())
names=['trt_b'+str(n) for n in (1,2,3,6)]
by={name:[r for r in runs if r['case']==name] for name in names}
fig,ax=plt.subplots(figsize=(8,4.6),layout='constrained')
for i,name in enumerate(names):
    values=[r['seconds'] for r in by[name]]
    if values:
        ax.scatter([i+(j-1)*.08 for j in range(len(values))], values, color='#3075a8')
        ax.hlines(statistics.median(values),i-.22,i+.22,color='#222',lw=2)
    else:
        ax.text(i,.04,'no result',transform=ax.get_xaxis_transform(),ha='center',color='gray')
ax.set(xticks=range(4),xticklabels=[x.replace('trt_','').upper() for x in names],ylabel='Seconds for all six cameras',xlabel='Native batch size',title='TensorRT FP32 • one frame, six cameras, car prompt')
ax.grid(axis='y',alpha=.25)
fig.savefig(graphs/'six_camera_latency.png',dpi=165)
plt.close(fig)
if quality:
    qs=[n for n in names if n in quality]
    fig,axes=plt.subplots(1,2,figsize=(9,4.5),layout='constrained')
    for ax,k,title in zip(axes,['min_iou','max_score_delta'],['Minimum matched IoU','Largest score difference']):
        vals=[quality[n][k] for n in qs];ax.bar([n.replace('trt_','').upper() for n in qs],vals,color='#397f70')
        for bar,v in zip(ax.patches,vals):
            if v is not None: ax.bar_label(bar.container if hasattr(bar,'container') else ax.containers[0],fmt='%.5f',padding=3);break
        ax.set_title(title);ax.margins(y=.13);ax.grid(axis='y',alpha=.22)
    fig.suptitle('Detection match vs. PyTorch FP32 • car, score > 0.3')
    fig.savefig(graphs/'quality.png',dpi=165);plt.close(fig)
# Capture interval is a host resource sample, including other OS users of the display GPU.
gpu=root/'execution'/'gpu.csv'
points=[]
series=[]
for log in [gpu,root/'retry-execution'/'gpu.csv']:
    if log.exists():
        with log.open(encoding='utf-8-sig') as f: samples=list(csv.DictReader(f))
        subset=[(datetime.fromisoformat(r['utc']),float(r['used_mib'])) for r in samples if r.get('used_mib','').replace('.','',1).isdigit()]
        if subset:series.append((log.parent.name,subset));points.extend(subset)
if points:
    t0=points[0][0]
    fig,ax=plt.subplots(figsize=(9,4.4),layout='constrained')
    for label,ss in series:
        ax.plot([(t-t0).total_seconds() for t,_ in ss],[v for _,v in ss],label=label)
    ax.set(title='Host GPU memory across export, build and inference',xlabel='Seconds after sampler started',ylabel='Device-wide MiB (2 s sampling)')
    ax.grid(alpha=.22);ax.legend();fig.savefig(graphs/'gpu_memory.png',dpi=165);plt.close(fig)
def med(values):return statistics.median(values) if values else None
details={}
for n in names:
    b=n[4:];r=by[n];engine=root/b/'engine.json';built=root/b/'build.json'
    files=[]
    if (root/b/'camera_quality.json').exists():
        camera_rows=json.loads((root/b/'camera_quality.json').read_text())
        iou=[v for c in camera_rows for v in c['current_trt_b1']['ious']]
        scores=[v for c in camera_rows for v in c['current_trt_b1']['score_deltas']]
        b1_quality={'min_iou':min(iou,default=None),'max_score_delta':max(scores,default=None),
                    'matched':sum(c['current_trt_b1']['matched'] for c in camera_rows),
                    'missing':sum(c['current_trt_b1']['missing'] for c in camera_rows),
                    'extra':sum(c['current_trt_b1']['extra'] for c in camera_rows),
                    'raw_parity':all(c['current_trt_b1']['raw_parity']['passed'] for c in camera_rows)}
    else:
        b1_quality=None
    sampled={}
    for phase,meta in stages.get(n,{}).items():
        file=root/b/(phase+'.log')
        if not file.exists():continue
        start=meta.get('started_unix')
        if start is None:
            start=stage_log_starts[n][phase]
        vals=[v for t,v in points if start<=t.timestamp()<=start+meta['seconds']] if gpu.exists() else []
        sampled[phase]={'peak_device_mib':max(vals,default=None),'samples':len(vals),'sampling_seconds':2}
    details[n]={'current_trt_b1_comparison':b1_quality,'device_wide_sampled':sampled,'status':'completed' if len(r)==3 else 'incomplete','repeats':len(r),'median_seconds':med([x['seconds'] for x in r]),'box_count':[x['box_count'] for x in r],
        'torch_peak_allocated_mib':max([x['peak_allocated_mib'] for x in r],default=None),'torch_peak_reserved_mib':max([x['peak_reserved_mib'] for x in r],default=None),
        'raw_same_as_warmup':all(x.get('same_raw_as_warmup') for x in r) if r else None,'engine':json.loads(engine.read_text()) if engine.exists() else None,
        'build':json.loads(built.read_text()) if built.exists() else None,'stages':stages.get(n),'quality':quality.get(n)}
(root/'summary.json').write_text(json.dumps(details,indent=2,allow_nan=False),encoding='utf-8')
print(json.dumps({n:{k:v for k,v in d.items() if k in ('status','median_seconds','box_count','quality')} for n,d in details.items()}))