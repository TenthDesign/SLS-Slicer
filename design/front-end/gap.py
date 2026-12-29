import trimesh, numpy as np
box=lambda x,y,z,a,b,c:trimesh.creation.box(extents=[x,y,z]).apply_translation([a+x/2,b+y/2,c+z/2])
G=[.3,.5,.7,1,1.5,2,3]
p=[box(73,20,4,0,0,0)]; x=0
for i in range(8):
    p.append(box(8,20,24,x,0,0)); x+=8+(G[i] if i<7 else 0)
q=[box(5,20,49,0,30,0)]; z=0
for i in range(8):
    q.append(box(30,20,5,0,30,z)); z+=5+(G[i] if i<7 else 0)
u=lambda l:trimesh.boolean.union(l,engine='manifold')
m=trimesh.util.concatenate([u(p),u(q)]); m.export('/mnt/project-files/tenth-slicer/tests/gap-test.stl')
print(m.is_watertight,x,z,m.extents)
