"""Program icon: a pixel notebook with the collapse crystal (붕괴, looked at design_banner/ref/png/Common_ManaGem_L_08.png) and a quill after Siena (white wing feather, gold four-point star).
Drawn as pixels by this script, no illustration is copied. 48, 32 and 16 are separate drawings.
python icon.py            -> web/img/icon_48.png, icon_32.png, icon_16.png, icon.ico
python icon.py sheet.png  -> also a sheet for looking at"""
import sys
from pathlib import Path
from PIL import Image, ImageDraw
P={'k':'#141a3a','n':'#1b2d72','b':'#2c4aa6','B':'#4467cc','g':'#d9a441','G':'#ffe08a','y':'#8f6420','p':'#f7f1e2','q':'#cbbfa6',
   'w':'#ffffff','s':'#d3d9f4','S':'#a3abd8','c':'#3f8fff','C':'#9ad0ff','r':'#d9482b','R':'#ff9a6e','o':'#8f2415','u':'#7c4bd6','U':'#c9acff','d':'#452389','h':'#fff6e0','e':'#e4eaff',
   'P':'#ffb3ff','m':'#e24be8','M':'#8d3fd0','v':'#4a2a8c','x':'#241a4e','t':'#8fe0ff','T':'#3aa0f0','D':'#1f4fc0','N':'#16286e','Q':'#ffe3ff'}
RGB={k:tuple(int(v[i:i+2],16) for i in (1,3,5))+(255,) for k,v in P.items()}

def put(g,x,y,c):
    if c!='.' and 0<=y<len(g) and 0<=x<len(g): g[y][x]=c
def stamp(g,x0,y0,rows):
    for y,r in enumerate(rows):
        for x,c in enumerate(r): put(g,x0+x,y0+y,c)
def outline(g,cells,c='k'):
    for x,y in cells:
        for a,b in ((1,0),(-1,0),(0,1),(0,-1)):
            if (x+a,y+b) not in cells: put(g,x+a,y+b,c)
def image(g):
    im=Image.new('RGBA',(len(g),)*2)
    for y,r in enumerate(g):
        for x,c in enumerate(r):
            if c!='.': im.putpixel((x,y),RGB[c])
    return im

def poly(g,pts,c):
    m=Image.new('1',(len(g),)*2); ImageDraw.Draw(m).polygon([(round(x),round(y)) for x,y in pts],fill=1,outline=1); q=m.load()
    out={(x,y) for y in range(len(g)) for x in range(len(g)) if q[x,y]}
    for x,y in out: put(g,x,y,c)
    return out
def line(g,a,b,c,keep=None):
    m=Image.new('1',(len(g),)*2); ImageDraw.Draw(m).line([tuple(map(round,a)),tuple(map(round,b))],fill=1); q=m.load()
    for y in range(len(g)):
        for x in range(len(g)):
            if q[x,y] and (keep is None or (x,y) in keep): put(g,x,y,c)

def large():
    g=[['.']*48 for _ in range(48)]
    # book
    for y in range(8,47):
        for x in range(2,38): put(g,x,y,'k' if x in(2,37) or y in(8,46) else 'n' if x<7 else 'b')
    for x,y in ((2,8),(37,8),(37,46),(2,46)): g[y][x]='.'
    for y in range(10,46): put(g,34,y,'p'); put(g,35,y,'p'); put(g,36,y,'q')
    for x in range(5,37): put(g,x,43,'p'); put(g,x,44,'p' if x<36 else 'q'); put(g,x,45,'q')
    for y in range(10,43): put(g,36,y,'q'); put(g,33,y,'n')
    for x in range(7,34): put(g,x,42,'n'); put(g,x,9,'B')
    for x in range(34,37): put(g,x,9,'n')
    for y in range(9,42): put(g,7,y,'B')
    for y in (14,25,36): stamp(g,0,y-1,['.kkkkk.','kGGGgyk','kggyyyk','.kkkkk.'])
    stamp(g,7,9,['GGGGg','GGGg.','GGg..','Gg...','g....']); stamp(g,7,38,['g....','Gg...','GGg..','GGGg.','GGGGg']); stamp(g,29,38,['....y','...gy','..ggy','.Gggy','GGggy'])
    # collapse crystal
    ox,oy=9,11; q=lambda *p:[(ox+x,oy+y) for x,y in p]
    top,ul,j1,j2,rt=(10,0),(1,4),(4,7),(12,9),(17,8); bl,f1,f2,br,tip=(0,19),(3,20),(9,21),(11,21),(4,25)
    body=poly(g,q(ul,top,rt,br,tip,bl),'N'); outline(g,body)
    poly(g,q(bl,f1,f2,br,tip),'N'); poly(g,q((1,20),f1,(6,21),tip),'M'); poly(g,q((1,20),(3,21),tip),'Q')
    poly(g,q(j2,rt,br,f2),'T'); poly(g,q((15,9),rt,(12,19)),'D')
    poly(g,q(j1,j2,f2,f1),'m'); poly(g,q((9,9),j2,(11,15),(8,15)),'v'); poly(g,q((7,15),(11,15),f2,(5,20)),'t'); poly(g,q((8,15),(10,15),(9,17)),'T'); poly(g,q(j1,(6,8),(5,20),f1),'P')
    poly(g,q(ul,j1,f1,bl),'v'); poly(g,q((3,7),j1,f1),'M')
    poly(g,q(top,rt,j2,j1),'m'); poly(g,q(top,rt,j2),'M'); poly(g,q(ul,top,j1),'P'); poly(g,q(ul,(7,1),(4,5)),'w')
    for a,b,c in ((ul,j1,'Q'),(j1,j2,'Q'),(j2,rt,'Q'),(j1,f1,'Q'),(j2,f2,'t'),(bl,br,'Q')): line(g,*q(a,b),c,body)
    for a,b,c in (((8,13),(6,18),'w'),((11,2),(13,8),'P'),((2,14),(1,9),'P'),((11,18),(14,12),'t')): line(g,*q(a,b),c,body)
    for x,y in ((8,13),(2,14),(11,18)):
        for a,b in ((0,0),(1,0),(-1,0),(0,1),(0,-1)):
            if (ox+x+a,oy+y+b) in body: put(g,ox+x+a,oy+y+b,'w')
    for a in (6,10): put(g,ox+a,oy+13,'w')
    put(g,ox+8,oy+11,'w'); put(g,ox+8,oy+15,'w')
    # flying pieces
    for x,y,t in ((27,12,['Pm','mM']),(8,34,['.P','mM']),(10,38,['Pm','.M']),(15,38,['tT','D.']),(19,36,['.t','TD']),(14,41,['M']),(25,16,['m'])): stamp(g,x,y,t)
    # quill
    L=[41,39,38,37,36,35,34,33,32,31,31,30,30,29,29,28,28,27,27,27,26,26,26,26,26,25,25,25,25,25]
    R=[44,45,45,45,45,44,43,45,45,45,44,43,41,43,43,42,41,40,38,40,39,38,37,35,33,34,33,31,29,27]
    f={(x,y+1) for y,(a,b) in enumerate(zip(L,R)) for x in range(a,b+1)}; outline(g,f)
    sh=lambda y:round(25+17*(max(0,31-y)/29)**1.2)
    for x,y in f: put(g,x,y,'s' if R[y-1]-x<=2 and y>5 and x>sh(y) else 'w')
    for y in (7,13,19,25):                                           # parted barbs
        for k in range(1,7):
            x=R[y-1]+1-k; t=y+1+k//3
            if x>sh(t)+1: put(g,x,t,'S')
    for y in range(2,31): put(g,sh(y),y,'S')
    nib={(24,35),(23,36),(24,36),(25,36),(22,37),(23,37),(24,37),(25,37),(21,38),(22,38),(23,38),(24,38),(21,39),(22,39),(23,39),(20,40),(21,40),(22,40),(20,41),(21,41),(19,42),(20,42),(19,43),(18,44)}
    outline(g,nib)
    for x,y in nib: put(g,x,y,'g')
    for x,y in ((23,36),(22,37),(21,38),(21,39),(20,40),(20,41),(19,42)): put(g,x,y,'G')
    for x,y in ((25,37),(24,38),(23,39),(22,40),(21,41)): put(g,x,y,'y')
    put(g,22,39,'k'); put(g,21,40,'k'); put(g,19,43,'h'); put(g,18,44,'h')
    star=['...G...','...G...','..GhG..','GGhwhGG','..Ghg..','...g...','...g...']
    outline(g,{(22+x,30+y) for y,q_ in enumerate(star) for x,c in enumerate(q_) if c!='.'}); stamp(g,22,30,star)
    return g

def big():
    g=[['.']*32 for _ in range(32)]
    # book: outline, spine, cover, page edges
    for y in range(5,31):
        for x in range(1,25):
            edge=x in(1,24) or y in(5,30); put(g,x,y,'k' if edge else 'n' if x<4 else 'b')
    for x,y in ((1,5),(24,5),(24,30),(1,30)): g[y][x]='.'
    for y in range(7,30): put(g,22,y,'p'); put(g,23,y,'q')
    for x in range(3,23): put(g,x,28,'p'); put(g,x,29,'q')
    put(g,22,28,'p'); put(g,23,28,'q'); put(g,23,29,'q'); put(g,2,28,'n'); put(g,2,29,'k')
    for x in range(4,22): put(g,x,6,'B')
    for y in range(6,28): put(g,4,y,'B')
    for y in range(6,28): put(g,21,y,'n')
    for x in range(4,22): put(g,x,27,'n')
    for y in (9,16,23): stamp(g,0,y,['kkk','GGg','kkk'])           # rings
    stamp(g,4,6,['GGg','Gg.','g..']); stamp(g,4,25,['g..','Gg.','GGg']); stamp(g,19,25,['..y','.gy','ggy'])
    # collapse crystal: white and magenta cap, dark left face, pink to cyan front, blue right face, flares and flying pieces
    ox,oy=6,7; q=lambda *p:[(ox+x,oy+y) for x,y in p]
    top,ul,j1,j2,rt=(7,0),(1,2),(3,4),(8,6),(11,5); bl,f1,f2,br,tip=(0,12),(2,13),(6,14),(8,14),(3,16)
    body=poly(g,q(ul,top,rt,br,tip,bl),'N'); outline(g,body)
    poly(g,q((1,13),f1,tip),'P'); poly(g,q(j2,rt,br,f2),'T'); poly(g,q((10,6),rt,(8,12)),'D')
    poly(g,q(j1,j2,f2,f1),'m'); poly(g,q((6,6),j2,(7,10),(6,10)),'x'); poly(g,q((5,11),(7,11),f2,(4,13)),'t'); poly(g,q(j1,(4,5),(3,13),f1),'P')
    poly(g,q(ul,j1,f1,bl),'v'); poly(g,q(top,rt,j2,j1),'m'); poly(g,q(top,rt,j2),'M'); poly(g,q(ul,top,j1),'P'); poly(g,q(ul,(5,1),(3,3)),'w')
    for a,b in ((ul,j1),(j1,j2),(j2,rt),(bl,br)): line(g,*q(a,b),'Q',body)
    for x,y in ((5,9),(1,9),(7,12)):
        for a,b in ((0,0),(1,0),(-1,0),(0,1),(0,-1)):
            if (ox+x+a,oy+y+b) in body: put(g,ox+x+a,oy+y+b,'w')
    for x,y,k in ((18,8,'m'),(5,24,'M'),(6,25,'P'),(12,24,'t'),(13,24,'T'),(10,25,'m')): put(g,x,y,k)
    # quill: a wing feather with parted barbs
    L=[99,28,26,25,24,23,22,21,20,20,19,19,18,18,18,17,17,17,17,17,17]
    R=[0,30,30,30,29,30,30,29,28,29,29,28,26,27,27,26,25,23,23,21,19]
    f={(x,y) for y,(a,b) in enumerate(zip(L,R)) for x in range(a,b+1)}
    outline(g,f)
    shaft={(28,2),(27,3),(26,4),(26,5),(25,6),(24,7),(24,8),(23,9),(22,10),(22,11),(21,12),(21,13),(20,14),(19,15),(19,16),(18,17),(18,18)}
    for x,y in f:
        mid=max((sx for sx,sy in shaft if sy==y),default=x); k=R[y]-x
        put(g,x,y,'S' if (x,y) in shaft else 'w' if x<mid else 's' if k<=1 and y>3 else 'w')
    for x,y in ((28,4),(27,8),(26,8),(25,12),(24,12),(22,17),(21,17),(20,19)): put(g,x,y,'S')
    # gold star where the feather meets the pen, then the nib
    star=['..G..','.GhG.','GhwhG','.GhG.','..g..']
    nib={(16,25),(15,25),(15,26),(14,26),(14,27),(13,28)}
    outline(g,nib)
    st={(15+x,20+y) for y,r in enumerate(star) for x,c in enumerate(r) if c!='.'}
    outline(g,st); stamp(g,15,20,star)
    for x,y in nib: put(g,x,y,'g')
    put(g,15,25,'G'); put(g,14,26,'G'); put(g,13,28,'h')
    return g

A16=['.............kk.','............kwwk','..kkkkkkkkkkwwsk','.knBBkkBBBkwwsk.','.knkkwmkbkwwSk..','kGkwPmMMkkwSsk..','.nkwPPPwkwwSk...','.nkvPmxTkwSsk...','.nkvPwxTkwSkqk..','kGkwPmtDGGkbqk..','.knkPttkGhGbqk..','.knbkwkbkGkbqk..','.knbbkkgkkbbqk..','.knnnkGknnnnqk..','..kpppkppppppk..','...kkkkkkkkkk...']

def rim(im,n=1):
    """The same picture with a pale line around it."""
    a=Image.new('RGBA',(im.width+2*n,)*2); m=Image.new('L',a.size); m.paste(im.getchannel('A'),(n,n)); from PIL import ImageFilter
    for _ in range(n): m=m.filter(ImageFilter.MaxFilter(3))
    a.paste(Image.new('RGBA',a.size,RGB['e']),(0,0),m); a.alpha_composite(im,(n,n)); return a

if __name__=='__main__':
    assert all(len(r)==16 for r in A16),[len(r) for r in A16]
    here=Path(__file__).resolve().parents[1]/"web/img"; l,a,s=image(large()),image(big()),image([list(r) for r in A16])
    for n,im in ((48,l),(32,a),(16,s)): im.save(here/f'icon_{n}.png')
    full=Image.new('RGBA',(256,256)); full.paste(l.resize((240,240),0),(8,8))
    sizes={16:s,32:a,48:l,64:a.resize((64,64),0),96:l.resize((96,96),0),256:full}
    full.save(here/'icon.ico',sizes=[(n,n) for n in sizes],append_images=[v for n,v in sizes.items() if n!=256])
    if len(sys.argv)>1:
        out=Image.new('RGB',(1200,620),'#e9edf7'); out.paste(Image.new('RGB',(600,620),'#1b2d72'),(600,0))
        for x0,v in ((0,(l,a,s)),(600,(rim(l),rim(a),rim(s)))):
            b=v[0].resize((v[0].width*9,)*2,0); out.paste(b,(x0+20,5),b); x=x0+20
            for im,k in ((v[0],2),(v[0],1),(v[1],3),(v[1],2),(v[1],1),(v[2],2),(v[2],1)):
                b=im.resize((im.width*k,)*2,0); out.paste(b,(x,480),b); x+=b.width+16
        out.save(sys.argv[1])
