"""Media-only perceptual checks; never used by the existing message reader."""
import math, hashlib, re, subprocess, tempfile
from pathlib import Path
from wechat_ops import _png_rows
VERSION="media-perceptual-v2-isometric"
SIZE=128

def dimensions(path):
    out=subprocess.run(["/usr/bin/sips","-g","pixelWidth","-g","pixelHeight",str(path)],check=True,capture_output=True,text=True).stdout
    return tuple(int(re.search(k+r":\s*(\d+)",out).group(1)) for k in ("pixelWidth","pixelHeight"))

def gray(path, *, trim=0, target=(SIZE,SIZE)):
    with tempfile.TemporaryDirectory(prefix="v30-media-") as td:
        src=Path(path)
        if trim:
            w,h=dimensions(src)
            if min(w,h)<=trim*2:raise ValueError("invalid media crop")
            dst=Path(td)/"crop.png"
            subprocess.run(["/usr/bin/sips","--cropToHeightWidth",str(h-2*trim),str(w-2*trim),"--cropOffset",str(trim),str(trim),str(src),"--out",str(dst)],check=True,capture_output=True)
            src=dst
        # Scale-to-fill proportionally (only integer rounding), then center-crop
        # the tiny aspect mismatch already checked by policy. Never stretch to a square.
        tw,th=target;sw,sh=dimensions(src);scale=max(tw/sw,th/sh)
        nw,nh=math.ceil(sw*scale),math.ceil(sh*scale)
        dst=Path(td)/"norm.png"
        subprocess.run(["/usr/bin/sips","-s","format","png","-z",str(nh),str(nw),str(src),"--out",str(dst)],check=True,capture_output=True)
        if (nw,nh)!=(tw,th):
            subprocess.run(["/usr/bin/sips","--cropToHeightWidth",str(th),str(tw),str(dst),"--out",str(dst)],check=True,capture_output=True)
        w,h,bpp,rows=_png_rows(str(dst))
        if (w,h)!=(tw,th) or bpp not in (3,4):raise ValueError("unsupported image")
        return [(299*r[x*bpp]+587*r[x*bpp+1]+114*r[x*bpp+2])/1000 for r in rows for x in range(w)]

def blur(a,w=SIZE,h=SIZE):
    out=[]
    for y in range(h):
        for x in range(w):
            out.append(sum(a[min(h-1,max(0,y+j))*w+min(w-1,max(0,x+i))]*(2 if j==0 else 1)*(2 if i==0 else 1) for j in (-1,0,1) for i in (-1,0,1))/16)
    return out

def ncc(a,b):
    ma=sum(a)/len(a);mb=sum(b)/len(b)
    va=sum((x-ma)**2 for x in a);vb=sum((x-mb)**2 for x in b)
    if min(va,vb)<1e-6:return 1.0 if max(abs(x-y) for x,y in zip(a,b))<.1 else 0.0
    return sum((x-ma)*(y-mb) for x,y in zip(a,b))/math.sqrt(va*vb)

def ssim(a,b,w=SIZE,h=SIZE):
    scores=[]
    for y in range(0,h,8):
        for x in range(0,w,8):
            aa=[a[(y+j)*w+x+i] for j in range(min(8,h-y)) for i in range(min(8,w-x))]
            bb=[b[(y+j)*w+x+i] for j in range(min(8,h-y)) for i in range(min(8,w-x))]
            n=len(aa);am=sum(aa)/n;bm=sum(bb)/n
            av=sum((v-am)**2 for v in aa)/n;bv=sum((v-bm)**2 for v in bb)/n
            cov=sum((u-am)*(v-bm) for u,v in zip(aa,bb))/n
            z=((2*am*bm+6.5025)*(2*cov+58.5225))/((am*am+bm*bm+6.5025)*(av+bv+58.5225))
            scores.append((z,max(av,bv)))
    detailed=[z for z,v in scores if v>=16]
    return sum(z for z,_ in scores)/len(scores),sum(detailed)/len(detailed) if detailed else 0.0

def compare(a,b,*,trim_a=0,trim_b=0):
    aw,ah=dimensions(a);bw,bh=dimensions(b)
    aw-=trim_a*2;ah-=trim_a*2;bw-=trim_b*2;bh-=trim_b*2
    if min(aw,ah,bw,bh)<=0:raise ValueError("bad dimensions")
    aspect_error=abs((aw/ah)/(bw/bh)-1)
    scale=SIZE/max(bw,bh);w,h=max(1,math.floor(bw*scale)),max(1,math.floor(bh*scale))
    if min(w,h)<16:raise ValueError("insufficient comparison area")
    ag=blur(gray(a,trim=trim_a,target=(w,h)),w,h);bg=blur(gray(b,trim=trim_b,target=(w,h)),w,h)
    full,detail=ssim(ag,bg,w,h)
    return {"ssim":full,"detail_ssim":detail,"ncc":ncc(ag,bg),"aspect_error":aspect_error,"a_dimensions":[aw,ah],"b_dimensions":[bw,bh],"normalization_dimensions":[w,h],"verifier_version":VERSION}

def accepted(scores,*,mode="content"):
    # Independent media policy; the existing reader's pixel gates are untouched.
    if mode=="thumbnail":
        return scores["aspect_error"]<=.015 and scores["ssim"]>=.90 and scores["detail_ssim"]>=.87 and scores["ncc"]>=.93
    return scores["aspect_error"]<=.025 and scores["ssim"]>=.84 and scores["detail_ssim"]>=.77 and scores["ncc"]>=.93
