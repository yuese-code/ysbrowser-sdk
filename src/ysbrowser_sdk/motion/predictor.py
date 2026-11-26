"""Independent CPU inference: conditional flow matching with a Transformer vector field."""
from dataclasses import dataclass
import json,math
from pathlib import Path
import numpy as np
import onnxruntime as ort

def _finite(v):return isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)

@dataclass
class TrajectoryPrediction:
    trajectory:list
    model_id:str
    task:str
    source:str
    duration_s:float
    predicted_cadence_s:float
    warnings:list
    attempts:int
    engine:str='conditional_flow_matching_transformer'

class MultitaskMouseModel:
    def __init__(self,path=None,*,steps=24,threads=2):
        if type(steps) is not int or not 4<=steps<=128:raise ValueError('steps must be 4..128')
        if type(threads) is not int or not 1<=threads<=16:raise ValueError('threads must be 1..16')
        self.path=Path(path) if path is not None else Path(__file__).parent/'assets'
        self.info=json.loads((self.path/'model.json').read_text(encoding='utf-8'))
        if self.info['schema']!='ys.mouse.conditional_flow_matching_transformer.v1':raise ValueError('Unsupported model')
        options=ort.SessionOptions();options.intra_op_num_threads=threads;options.inter_op_num_threads=1
        self.session=ort.InferenceSession(str(self.path/'vector_field.onnx'),sess_options=options,providers=['CPUExecutionProvider'])
        self.steps=steps

    @property
    def model_id(self):return self.info['model_id']

    def _rng(self,seed):
        if seed is not None and type(seed) is not int:raise ValueError('seed must be int or None')
        return np.random.default_rng(None if seed is None else seed%(2**64))

    def _draw(self,g,raw_condition,rng,count=1):
        condition=((np.asarray(raw_condition)-g['c_mean'])/g['c_scale']).astype('float32')
        condition=np.broadcast_to(condition,(count,3)).copy();mask=np.array(g['mask'],dtype='float32')[None]
        x=rng.normal(size=(count,64,2)).astype('float32')*mask;group=np.full(count,g['index'],dtype='int64')
        def velocity(value,t):
            return self.session.run(None,{'x':value.astype('float32'),'t':np.full(count,t,dtype='float32'),'condition':condition,'group':group})[0]
        h=1/self.steps
        for i in range(self.steps):
            v0=velocity(x,i*h);euler=x+h*v0
            v1=velocity(euler,(i+1)*h);x=(x+.5*h*(v0+v1))*mask
        return x*np.array(g['scale'])+g['mean']

    def generate(self,dx,dy=0,*,task='drag',source=None,duration_s=None,seed=None,allow_extrapolation=False,n_points=None):
        if not all(_finite(v) for v in (dx,dy)):raise ValueError('dx and dy must be finite')
        if source is not None and not isinstance(source,str):raise TypeError('source must be one source name')
        if duration_s is not None and (not _finite(duration_s) or not 0<duration_s<=30):raise ValueError('duration_s must be in (0,30]')
        if n_points is not None and (type(n_points) is not int or not 2<=n_points<=4096):raise ValueError('n_points must be 2..4096')
        rng=self._rng(seed);task={'hover':'move','click':'approach_click'}.get(task,task)
        routes={'move':'move','approach_click':'click','drag':'drag'}
        if task not in routes:raise ValueError('Supported trajectory tasks are move, hover, click and drag')
        key=source+'__'+task if source else self.info['default_routes'][routes[task]]
        if key not in self.info['groups']:raise ValueError('No trained task/source branch: '+key)
        g=self.info['groups'][key];distance=math.hypot(dx,dy);warnings=[]
        if distance==0:
            duration=duration_s or .016
            return TrajectoryPrediction([[0,0,0],[0,0,duration]],self.model_id,task,g['source'],duration,duration,
                                        ['Stationary request; no nonzero movement was sampled.'],0,'stationary')
        c=np.array([math.log(distance),dx/distance,dy/distance]);lo,hi=g['domain']['distance']
        out_of_domain=not lo-1e-4<=distance<=hi+1e-4
        out_of_domain|=any(c[j+1]<g['domain']['direction_low'][j]-.02 or c[j+1]>g['domain']['direction_high'][j]+.02 for j in (0,1))
        if out_of_domain:
            if not allow_extrapolation:raise ValueError(f'Outside observed distance/direction domain for {key} ({lo:.1f}..{hi:.1f}px); select a suitable source or explicitly enable extrapolation')
            warnings.append('Outside observed distance/direction domain; extrapolation quality is unvalidated.')
        grid=np.linspace(0,1,65)
        for attempt in range(1,9):
            value=self._draw(g,c,rng)[0]
            if not np.isfinite(value).all() or not -8<value[-1,0]<5 or not -10<value[-1,1]<2:continue
            predicted_duration=float(np.exp(value[-1,0]));cadence=float(np.exp(value[-1,1]))
            if not g['domain']['duration'][0]<=predicted_duration<=g['domain']['duration'][1]:continue
            uv=np.c_[grid,np.zeros(65)];uv[1:-1]+=value[:63]
            if np.max(np.abs(uv[:,1]))>2 or np.linalg.norm(np.diff(uv,axis=0),axis=1).sum()>6:continue
            duration=float(duration_s) if duration_s is not None else predicted_duration
            count=n_points or int(np.clip(math.ceil(duration/max(.001,cadence))+1,8,2049))
            ts=np.linspace(0,duration,count);u=np.interp(ts/duration,grid,uv[:,0]);v=np.interp(ts/duration,grid,uv[:,1])
            points=np.c_[dx*u-dy*v,dy*u+dx*v,ts];points[0]=[0,0,0];points[-1]=[dx,dy,duration]
            warnings.append('Sampling uses learned median cadence; native event-interval jitter is not modeled.')
            if g['source']!='user_mousedata':warnings.append('Source pixel domain is not calibrated to browser CSS pixels.')
            return TrajectoryPrediction(points.tolist(),self.model_id,task,g['source'],duration,cadence,warnings,attempt)
        raise ValueError('No valid trajectory in 8 bounded Transformer samples; no silent analytic fallback')

    def generate_single_trajectory(self,end_x,**kwargs):
        r=self.generate(end_x,**kwargs)
        return dict(trajectory=r.trajectory,end_x=float(end_x),end_y=r.trajectory[-1][1],total_points=len(r.trajectory),
                    duration_s=r.duration_s,predicted_cadence_s=r.predicted_cadence_s,model_id=r.model_id,
                    source=r.source,engine=r.engine,warnings=r.warnings)

    def sample_click_hold(self,*,button='left',source='bogazici',seed=None):
        if button not in ('left','right'):raise ValueError('Only left/right click timing has training data')
        key=source+'__click_'+button
        if key not in self.info['groups']:raise ValueError('No trained click-hold branch: '+key)
        g=self.info['groups'][key];rng=self._rng(seed)
        for _ in range(8):
            logtime=self._draw(g,[0,0,0],rng)[0,-1,0]
            if not math.isfinite(logtime) or not -8<logtime<5:continue
            duration=float(np.exp(logtime))
            if g['domain']['duration'][0]<=duration<=g['domain']['duration'][1]:
                return dict(hold_ms=duration*1000,button=button,source=source,model_id=self.model_id,
                            engine='conditional_flow_matching_transformer')
        raise ValueError('No valid click duration in bounded samples')
