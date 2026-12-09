"""Pure NumPy single-Piper-arm kinematics. No robot SDK, CAN, HTTP, or motor output."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET
import numpy as np

EXPECTED_URDF_SHA256='c1a5c29ae9b91160557ed02bddd47365a71f0eb1653abb4997eb34f124021486'
class Rejected(ValueError):pass

def vector(value,n):
    a=np.asarray(value,dtype=float)
    if a.shape!=(n,) or not np.all(np.isfinite(a)):raise Rejected('Expected finite vector length '+str(n))
    return a

def skew(a):
    x,y,z=a
    return np.array([[0.,-z,y],[z,0.,-x],[-y,x,0.]])

def rotation(axis,angle):
    k=skew(axis)
    return np.eye(3)+math.sin(angle)*k+(1-math.cos(angle))*(k@k)

def rpy_matrix(rpy):
    r,p,y=rpy
    return rotation([0,0,1],y)@rotation([0,1,0],p)@rotation([1,0,0],r)

def rotation_log(r):
    c=float(np.clip((np.trace(r)-1)/2,-1,1));angle=math.acos(c)
    vee=np.array([r[2,1]-r[1,2],r[0,2]-r[2,0],r[1,0]-r[0,1]])
    if angle<1e-7:return .5*vee
    if math.pi-angle<1e-5:
        vals,vecs=np.linalg.eigh((r+r.T)/2)
        axis=vecs[:,np.argmax(vals)]
        if np.dot(axis,vee)<0:axis=-axis
        return axis*angle
    return vee*(angle/(2*math.sin(angle)))

def parse_triplet(text,default):
    return vector([float(x) for x in (text or default).split()],3)

def validate_target(data):
    if not isinstance(data,dict):raise Rejected('Target must be an object')
    if data.get('scope')!='single_piper_arm' or data.get('frame')!='base_link' or data.get('tip')!='link6':
        raise Rejected('Only single_piper_arm local base_link to link6 is supported')
    if data.get('length_unit')!='m' or data.get('angle_unit')!='rad':raise Rejected('Explicit m/rad units required')
    xyz=vector(data.get('position'),3);r=np.asarray(data.get('rotation_matrix'),dtype=float)
    if r.shape!=(3,3) or not np.all(np.isfinite(r)) or not np.allclose(r.T@r,np.eye(3),atol=1e-6,rtol=0) or abs(np.linalg.det(r)-1)>1e-6:
        raise Rejected('Expected a proper rotation matrix')
    t=np.eye(4);t[:3,:3]=r;t[:3,3]=xyz
    return t

def target_packet(t):
    return {'scope':'single_piper_arm','frame':'base_link','tip':'link6','length_unit':'m','angle_unit':'rad','position':t[:3,3].tolist(),'rotation_matrix':t[:3,:3].tolist()}

class PiperKinematics:
    def __init__(self,urdf):
        self.path=Path(urdf);raw=self.path.read_bytes();self.sha256=hashlib.sha256(raw).hexdigest()
        if self.sha256!=EXPECTED_URDF_SHA256:raise Rejected('URDF fingerprint differs from inspected onboard model')
        tree=ET.fromstring(raw);by_child={j.find('child').get('link'):j for j in tree.findall('joint')}
        chain=[];child='link6';seen=set()
        while child!='base_link':
            if child in seen or child not in by_child:raise Rejected('Invalid URDF chain')
            seen.add(child);j=by_child[child];chain.append(j);child=j.find('parent').get('link')
        chain.reverse();self.joints=[]
        for j in chain:
            if j.get('type')!='revolute' or j.find('mimic') is not None:raise Rejected('Only the six inspected revolute joints are supported')
            o=j.find('origin');a=j.find('axis');limit=j.find('limit')
            if limit is None:raise Rejected('Missing joint limit')
            axis=parse_triplet(a.get('xyz') if a is not None else None,'1 0 0')
            norm=np.linalg.norm(axis)
            if norm<1e-12:raise Rejected('Zero joint axis')
            axis=axis/norm
            transform=np.eye(4)
            transform[:3,:3]=rpy_matrix(parse_triplet(o.get('rpy') if o is not None else None,'0 0 0'))
            transform[:3,3]=parse_triplet(o.get('xyz') if o is not None else None,'0 0 0')
            self.joints.append({'name':j.get('name'),'axis':axis,'origin':transform,'lower':float(limit.get('lower')),'upper':float(limit.get('upper'))})
        if [j['name'] for j in self.joints]!=['joint'+str(i) for i in range(1,7)]:raise Rejected('Unexpected joint order')
        self.lower=np.array([j['lower'] for j in self.joints]);self.upper=np.array([j['upper'] for j in self.joints])
        if not np.all(np.isfinite([self.lower,self.upper])) or np.any(self.lower>=self.upper):raise Rejected('Invalid joint limits')
        self.reach_bound=sum(np.linalg.norm(j['origin'][:3,3]) for j in self.joints)

    def q_checked(self,q,unit='rad'):
        if unit!='rad':raise Rejected('Joint values must explicitly use rad')
        q=vector(q,6)
        if np.any(q<self.lower-1e-10) or np.any(q>self.upper+1e-10):raise Rejected('Joint angle violates inspected URDF limits')
        return q

    def fk(self,q,unit='rad',jacobian=False):
        q=self.q_checked(q,unit);t=np.eye(4);axes=[];origins=[]
        for angle,j in zip(q,self.joints):
            t=t@j['origin'];axes.append(t[:3,:3]@j['axis']);origins.append(t[:3,3].copy())
            rot=np.eye(4);rot[:3,:3]=rotation(j['axis'],angle);t=t@rot
        if not jacobian:return t
        jac=np.column_stack([np.r_[np.cross(a,t[:3,3]-p),a] for a,p in zip(axes,origins)])
        return t,jac

    def ik(self,target,seed,unit='rad',max_iterations=400):
        goal=validate_target(target);q=self.q_checked(seed,unit).copy()
        if not isinstance(max_iterations,int) or not 1<=max_iterations<=2000:raise Rejected('Invalid iteration budget')
        position_tolerance=1e-4;rotation_tolerance=1e-3
        reason='iteration_limit';iterations=0
        if np.linalg.norm(goal[:3,3])>self.reach_bound+position_tolerance:
            reason='outside_conservative_reach_bound'
        else:
            for iterations in range(max_iterations):
                current,jac=self.fk(q,jacobian=True)
                e=np.r_[goal[:3,3]-current[:3,3],rotation_log(goal[:3,:3]@current[:3,:3].T)]
                if np.linalg.norm(e[:3])<=position_tolerance and np.linalg.norm(e[3:])<=rotation_tolerance:
                    reason='converged';break
                weights=np.array([1.,1.,1.,.2,.2,.2]);weighted=e*weights;jw=jac*weights[:,None]
                damping=.01
                step=jw.T@np.linalg.solve(jw@jw.T+(damping*damping)*np.eye(6),weighted)
                scale=max(1.,float(np.max(np.abs(step)))/.15);step/=scale
                old=float(weighted@weighted);improved=False
                for factor in (1.,.5,.25,.125,.0625):
                    candidate=np.clip(q+factor*step,self.lower,self.upper);ct=self.fk(candidate)
                    ce=np.r_[goal[:3,3]-ct[:3,3],rotation_log(goal[:3,:3]@ct[:3,:3].T)]*weights
                    if float(ce@ce)<old-1e-16:
                        q=candidate;improved=True;break
                if not improved:reason='stalled_or_limit_constrained';break
        actual=self.fk(q);pe=float(np.linalg.norm(goal[:3,3]-actual[:3,3]));re=float(np.linalg.norm(rotation_log(goal[:3,:3]@actual[:3,:3].T)))
        success=pe<=position_tolerance and re<=rotation_tolerance
        return {'mode':'offline_single_arm_kinematics','converged':success,'reason':'converged' if success else reason,'iterations':iterations,'joints_rad':q.tolist(),'joints_deg':np.degrees(q).tolist(),'position_error_m':pe,'orientation_error_rad':re,'position_tolerance_m':position_tolerance,'orientation_tolerance_rad':rotation_tolerance,'joint_limits_compliant':bool(np.all(q>=self.lower)&np.all(q<=self.upper)),'achieved_tip_pose':target_packet(actual),'target':target,'urdf_sha256':self.sha256,'collision_checked':False,'mount_transform_verified':False,'tcp_transform_verified':False,'robot_execution_ready':False,'motor_command_sent':False}

    def human_to_dual_arm_candidates(self,*args,**kwargs):
        raise Rejected('Not implemented: verified RGB-D timing/calibration, dual-arm mount/TCP transforms, human association, contact geometry and collision checks are required. No candidates produced.')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--urdf',type=Path,default=Path(__file__).with_name('piper_description.urdf'))
    p.add_argument('--input',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();k=PiperKinematics(a.urdf);data=json.loads(a.input.read_text())
    if data.get('operation')=='fk':
        result={'tip_pose':target_packet(k.fk(data['joints'],data.get('joint_unit'))),'joint_limits_compliant':True,'collision_checked':False,'robot_execution_ready':False,'motor_command_sent':False,'urdf_sha256':k.sha256}
    elif data.get('operation')=='ik':result=k.ik(data['target'],data['seed_joints'],data.get('joint_unit'))
    else:raise Rejected('Only fk and ik numerical operations supported')
    with a.output.open('x') as f:json.dump(result,f,indent=2,allow_nan=False)
    print(json.dumps({'output':str(a.output),'converged':result.get('converged'),'robot_execution_ready':False}))
if __name__=='__main__':main()
