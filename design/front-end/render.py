from scipy.ndimage import uniform_filter
import numpy as np, trimesh, json, math
from PIL import Image
from xeroform.bodies import bodies_in
from xeroform.tightpack import pack_tight
from xeroform.nesting import _turned, plan
from shapely.geometry import Polygon
from shapely.ops import unary_union
from PIL import ImageFilter
bs=[b.mesh.copy() for b in bodies_in('/tmp/w/packing-test.stl')[0][1:]]
for m in bs: m.apply_translation([*(-(m.bounds[0]+m.bounds[1])[:2]/2),-m.bounds[0][2]])
SHAPES=[("Ring",(22,46,46)),("Channel",(24,26,40)),("Cup",(30,30,30)),("Plate",(4,40,50)),("Ball",(22,22,22)),("Bracket",(14,27.5,34)),("Bar",(8,8,68)),("Rod",(8,8,72)),("Rod",(10,10,60)),("Donut",(6,32,32)),("Cone",(20,20,26)),("Small ball",(14,14,14)),("Joined cubes",(12,12,24))]
near=lambda m:min(SHAPES,key=lambda q:sum(abs(a-b) for a,b in zip(q[1],sorted(m.extents))))[0]
from collections import Counter
nm=[near(m) for m in bs];tot=Counter(nm);seen=Counter();names=[]
for n in nm: seen[n]+=1;names.append(f'{n} {seen[n]}' if tot[n]>1 else n)
PAL=['#F9CDB6','#BFE0D0','#D5CCF0','#F6E3A8','#F4C3CF','#B4D5F0']
order=['Ring','Cup','Channel','Plate','Ball','Bracket 1','Bracket 2','Bar','Rod 1','Rod 2','Rod 3','Donut','Cone','Small ball','Joined cubes']
colr={n:PAL[order.index(n)%6] for n in names}
V=(95,95,115)
pk=pack_tight(bs,V,3,seconds=25); un=plan(bs,V,3)
H=lambda ps:max(p.position[2]+p.size[2] for p in ps)
print(H(un),H(pk))
yaw,el=math.radians(-35),math.radians(30)
cy,sy,ce,se=math.cos(yaw),math.sin(yaw),math.cos(el),math.sin(el)
R=np.array([cy,-sy,0]);A=np.array([sy,cy,0]);Z=np.array([0,0,1.]);U=ce*Z+se*A;D=ce*A-se*Z
S=2; W,Hh=1000*S,820*S; sc=6.6*S; org=np.array([W/2,Hh*0.60]); c0=np.array([0,0,20.])
proj=lambda p:np.stack([org[0]+((p-c0)@R)*sc,org[1]-((p-c0)@U)*sc,(p-c0)@D],-1)
pal=[(214,219,224)]
L=np.array([-.45,-.5,.74]);L/=np.linalg.norm(L)
hx=lambda c:np.array([int(c[k:k+2],16) for k in(1,3,5)],float)
def tri(t,cb):
    x0,y0=np.floor(t[:,:2].min(0)).astype(int);x1,y1=np.ceil(t[:,:2].max(0)).astype(int)
    x0,y0=max(x0,0),max(y0,0);x1,y1=min(x1,W-1),min(y1,Hh-1)
    if x1<x0 or y1<y0: return
    X,Y=np.meshgrid(np.arange(x0,x1+1),np.arange(y0,y1+1));a,b,c=t;d=(b[1]-c[1])*(a[0]-c[0])+(c[0]-b[0])*(a[1]-c[1])
    if abs(d)<1e-9: return
    u=((b[1]-c[1])*(X-c[0])+(c[0]-b[0])*(Y-c[1]))/d; v=((c[1]-a[1])*(X-c[0])+(a[0]-c[0])*(Y-c[1]))/d
    cb(slice(y0,y1+1),slice(x0,x1+1),u,v,1-u-v,(u>=-1e-6)&(v>=-1e-6)&(1-u-v>=-1e-6))
def draw(ps,name):
    zb=np.full((Hh,W),1e9);im=np.zeros((Hh,W,3));al=np.zeros((Hh,W));sh=np.zeros((Hh,W))
    for p in ps:
        m=_turned(bs[p.item],p.turn).apply_translation(p.position); col=hx(colr[names[p.item]])
        f=m.vertices.copy(); f[:,2]=0
        def shad(yy,xx,u,v,w,ok): sh[yy,xx][ok]=1
        for t in proj(f[m.faces].reshape(-1,3)).reshape(-1,3,3): tri(t,shad)
        q=trimesh.graph.smooth_shade(m,angle=.6); vn=q.vertex_normals
        for t,fc,nr in zip(proj(q.triangles.reshape(-1,3)).reshape(-1,3,3),q.faces,q.face_normals):
            if nr@D>0: continue
            N=vn[fc]
            def px(yy,xx,u,v,w,ok):
                z=u*t[0,2]+v*t[1,2]+w*t[2,2]; ok=ok&(z<zb[yy,xx]); zb[yy,xx][ok]=z[ok]
                n=u[...,None]*N[0]+v[...,None]*N[1]+w[...,None]*N[2]; n/=np.linalg.norm(n,axis=-1,keepdims=True)+1e-9
                l=.5+.5*(n@L); g=np.clip(l,0,1)[...,None]
                c=col*(.70+.36*g)+np.array([10,12,26])*(1-g)
                im[yy,xx][ok]=np.clip(c,0,255)[ok]; al[yy,xx][ok]=1
            tri(t,px)
    # soft contact shading: darken where neighbours nearby are closer to the camera
    z=np.where(al>0,zb,60); bl=uniform_filter(z,37)
    im*=(1-np.clip((z-bl)/40,0,.22))[...,None]
    s=np.asarray(Image.fromarray((sh*255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(26)))/255*.30
    o=np.zeros((Hh,W,4)); o[...,:3]=np.where(al[...,None]>0,im,np.array([70,98,135])); o[...,3]=np.where(al>0,1,s)*255
    Image.fromarray(o.astype(np.uint8)).resize((1600,1312),Image.LANCZOS).save(f'/tmp/w/{name}.png',optimize=True)
draw(un,'soft-loose');draw(pk,'soft-packed')
cor=np.array([[x,y,z] for z in(0,115) for x,y in((-47.5,-47.5),(47.5,-47.5),(47.5,47.5),(-47.5,47.5))],float)
box=(proj(cor)[:,:2]/S).round(1).tolist()
layers=[]
full=trimesh.util.concatenate([_turned(bs[p.item],p.turn).apply_translation(p.position) for p in pk]); h=H(pk)
for k in range(16):
    z=h*(k+.5)/16; ds=[]
    for p in pk:
        d=''
        m=_turned(bs[p.item],p.turn).apply_translation(p.position); s=m.section([0,0,1],[0,0,z])
        if s is None: continue
        for q in s.discrete:
            q=trimesh.path.simplify.resample_path if 0 else np.asarray(q)[:,:2]
            g=Polygon(q).simplify(.12) if len(q)>3 else None
            if g and g.geom_type=='Polygon': d+='M'+'L'.join(f'{x+47.5:.1f} {47.5-y:.1f}' for x,y in g.exterior.coords[:-1])+'Z'
        if d: ds.append({'d':d,'c':colr[names[p.item]]})
    layers.append({'z':round(z,1),'s':ds})
json.dump(dict(parts=[[n,colr[n]] for n in order if n in names],box=box,layers=layers,loose=round(H(un),1),packed=round(h,1)),open('/tmp/w/scene2.json','w'))
print(names,box)
