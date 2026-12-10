
const cv=document.getElementById('cv'), ctx=cv.getContext('2d');
const statusEl=document.getElementById('map-status'), detailEl=document.getElementById('detail');
const uidEl=document.getElementById('uid');
if(window.Mem0UI&&uidEl)uidEl.value=window.Mem0UI.getUser();
const PALETTE=['#e8ecf4','#f0c674','#82aaff','#c792ea','#7fd18b','#f28b82','#7dd3fc','#e5a0a0'];
function colorFor(p){if(!p)return '#8a8f98';let h=0;for(const c of p)h=(h*31+c.charCodeAt(0))>>>0;return PALETTE[h%PALETTE.length];}
function hashN(s){let h=2166136261;for(const c of s){h^=c.charCodeAt(0);h=Math.imul(h,16777619);}return (h>>>8)%10000/10000;}
function dirOf(s,R){const u=hashN(s),v=hashN(s+'#2'),th=u*Math.PI*2,ph=Math.acos(2*v-1);return [R*Math.sin(ph)*Math.cos(th),R*Math.cos(ph)*0.72,R*Math.sin(ph)*Math.sin(th)];}
function token(){return window.Mem0UI?window.Mem0UI.getToken():(window.__MEM0_TOKEN__||'');}
function headers(){const t=token();return t?{Authorization:'Bearer '+t}:{};}
function showStatus(m){statusEl.textContent=m;}
const ENT_REST_MIN=34, ENT_REST_MAX=118, SUP_REST=64;
function edgeW(e){const w=Number(e&&e.weight);return Math.max(0.1,Math.min(1,(Number.isFinite(w)&&w>0)?w:0.5));}
function weightedDistances(){const el=document.getElementById('t-dist');return !el||!!el.checked;}
function restFor(e){
  if(e.type==='supersedes')return weightedDistances()?SUP_REST:105;
  if(!weightedDistances())return 62;
  const w=edgeW(e);
  return ENT_REST_MIN+(ENT_REST_MAX-ENT_REST_MIN)*(1-w);
}
function springK(e){
  if(e.type!=='entity'||!weightedDistances())return 0.02;
  return 0.012+0.018*edgeW(e);
}
let W=0,H=0,DPR=1,nodes=[],edges=[],clusters=[],byId=new Map(),projAnchor={};
let yaw=0.4,pitch=-0.35,zoom=1,selected=null;
function resize(){const r=cv.getBoundingClientRect();DPR=Math.min(window.devicePixelRatio||1,2);W=r.width;H=r.height;cv.width=W*DPR;cv.height=H*DPR;}
window.addEventListener('resize',resize);
function visNode(n){
  if(n.kind==='entity'&&!document.getElementById('t-ent').checked)return false;
  if(n.status==='superseded'&&!document.getElementById('t-sup').checked)return false;
  return true;
}
function visEdge(e){
  if(e.type==='supersedes'&&!document.getElementById('t-temp').checked)return false;
  const a=byId.get(e.source),b=byId.get(e.target);
  return a&&b&&visNode(a)&&visNode(b);
}
function step(){
  for(const n of nodes){
    if(n.kind==='memory'){const a=projAnchor[n.project||'(no project)'];if(a){n.vx+=(a[0]-n.x)*0.012;n.vy+=(a[1]-n.y)*0.012;n.vz+=(a[2]-n.z)*0.012;}}
  }
  const cent={};
  for(const e of edges){if(e.type!=='entity')continue;const m=byId.get(e.source);if(!m)continue;const c=cent[e.target]||(cent[e.target]=[0,0,0,0]);c[0]+=m.x;c[1]+=m.y;c[2]+=m.z;c[3]++;}
  for(const n of nodes){if(n.kind!=='entity')continue;const c=cent[n.id];if(!c)continue;n.vx+=(c[0]/c[3]-n.x)*0.03;n.vy+=(c[1]/c[3]-n.y)*0.03;n.vz+=(c[2]/c[3]-n.z)*0.03;}
  for(const e of edges){if(!visEdge(e))continue;const a=byId.get(e.source),b=byId.get(e.target);if(!a||!b)continue;
    const rest=restFor(e);
    let dx=b.x-a.x,dy=b.y-a.y,dz=b.z-a.z;const d=Math.sqrt(dx*dx+dy*dy+dz*dz)||0.001;
    const f=(d-rest)/d*springK(e);dx*=f;dy*=f;dz*=f;
    a.vx+=dx;a.vy+=dy;a.vz+=dz;b.vx-=dx;b.vy-=dy;b.vz-=dz;
  }
  const vis=nodes.filter(visNode);
  for(let i=0;i<vis.length;i++){const a=vis[i];for(let j=i+1;j<vis.length;j++){const b=vis[j];
    const dx=a.x-b.x,dy=a.y-b.y,dz=a.z-b.z;const d2=dx*dx+dy*dy+dz*dz+0.01;if(d2>12000)continue;
    const f=Math.min(700/d2,0.5)/Math.sqrt(d2)*0.02;
    a.vx+=dx*f;a.vy+=dy*f;a.vz+=dz*f;b.vx-=dx*f;b.vy-=dy*f;b.vz-=dz*f;
  }}
  let maxV=0;
  for(const n of vis){n.vx*=0.86;n.vy*=0.86;n.vz*=0.86;n.x+=n.vx;n.y+=n.vy;n.z+=n.vz;maxV=Math.max(maxV,Math.abs(n.vx),Math.abs(n.vy),Math.abs(n.vz));}
  return maxV;
}
function project(p){
  const cy=Math.cos(yaw),sy=Math.sin(yaw),cp=Math.cos(pitch),sp=Math.sin(pitch);
  const x=p.x*cy+p.z*sy,z=-p.x*sy+p.z*cy;
  const y2=p.y*cp-z*sp,z2=p.y*sp+z*cp;
  const fov=460,s=fov/Math.max(60,fov-z2)*zoom;
  return {x:W/2+x*s,y:H/2+y2*s,s:s,z:z2};
}
function draw(){
  ctx.setTransform(DPR,0,0,DPR,0,0);
  ctx.fillStyle='#07070c';ctx.fillRect(0,0,W,H);
  if(!nodes.length)return;
  const vis=nodes.filter(visNode);
  const pos=new Map();for(const n of vis)pos.set(n.id,project(n));
  ctx.textAlign='center';
  for(const c of clusters){const a=projAnchor[c.label];if(!a)continue;const p=project({x:a[0],y:a[1],z:a[2]});
    ctx.globalAlpha=Math.min(0.85,0.4*zoom+0.15);ctx.font='600 11px system-ui';ctx.fillStyle='#cfd6e4';
    ctx.fillText(c.label.toUpperCase()+' — '+c.count+' nodes',p.x,p.y);}
  ctx.globalAlpha=1;
  for(const e of edges){if(!visEdge(e))continue;const a=pos.get(e.source),b=pos.get(e.target);if(!a||!b)continue;
    const sel=selected&&(e.source===selected.id||e.target===selected.id);
    ctx.strokeStyle=e.type==='supersedes'?'rgba(240,199,116,'+(sel?0.95:0.55)+')':'rgba(180,190,210,'+((0.06+0.22*Math.min(1,e.weight))*(sel?2.4:1))+')';
    ctx.lineWidth=e.type==='supersedes'?1.4:0.7;
    ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();
  }
  const sorted=[...vis].sort((a,b)=>pos.get(a.id).z-pos.get(b.id).z);
  const linked=new Set();
  if(selected)for(const e of edges){if(e.source===selected.id)linked.add(e.target);if(e.target===selected.id)linked.add(e.source);}
  for(const n of sorted){const p=pos.get(n.id);n._sx=p.x;n._sy=p.y;
    const base=n.kind==='memory'?3+Math.sqrt(n.degree||0)*1.4:1.7;
    const r=Math.max(1.1,base*(p.s/340)*(n===selected?1.8:1));
    ctx.globalAlpha=n.status==='superseded'?0.45:Math.min(1,0.4+p.s/380);
    ctx.fillStyle=n.kind==='entity'?'#9aa0ad':colorFor(n.project);
    ctx.beginPath();ctx.arc(p.x,p.y,r,0,Math.PI*2);ctx.fill();
    if(selected&&(n.id===selected.id||linked.has(n.id))){ctx.strokeStyle='#fff';ctx.lineWidth=1;ctx.stroke();}
    const show=n.kind==='memory'&&(n.degree>=4||n===selected||zoom>1.7);
    if(show){ctx.globalAlpha=Math.min(1,(n.status==='superseded'?0.5:0.9));ctx.font='10px system-ui';ctx.fillStyle='#dfe6f2';
      const lab=(n.label||'').split(' ').filter(Boolean).join(' ').slice(0,44);ctx.fillText(lab,p.x,p.y-r-4);}
    ctx.globalAlpha=1;
  }
}
let settled=false,settleBudget=0;
function wakeSim(){settled=false;settleBudget=260;}
function frame(){
  // Simulation sleeps once the layout settles (or the step budget runs
  // out): nothing moves on its own. It wakes on load/toggle changes.
  if(!settled&&nodes.length){const s=Math.max(step(),step());settleBudget-=2;if(s<0.03||settleBudget<=0)settled=true;}
  draw();requestAnimationFrame(frame);
}
let dragging=false,lastX=0,lastY=0,moved=0,pointers=new Map(),pinchD=0;
cv.addEventListener('pointerdown',e=>{pointers.set(e.pointerId,[e.clientX,e.clientY]);dragging=true;moved=0;lastX=e.clientX;lastY=e.clientY;try{cv.setPointerCapture(e.pointerId);}catch(_){}});
cv.addEventListener('pointermove',e=>{
  if(!pointers.has(e.pointerId))return; pointers.set(e.pointerId,[e.clientX,e.clientY]);
  if(pointers.size===2){const pts=[...pointers.values()];const d=Math.hypot(pts[0][0]-pts[1][0],pts[0][1]-pts[1][1]);if(pinchD)zoom=Math.min(3.5,Math.max(0.35,zoom*d/pinchD));pinchD=d;moved+=5;return;}
  const dx=e.clientX-lastX,dy=e.clientY-lastY;lastX=e.clientX;lastY=e.clientY;moved+=Math.abs(dx)+Math.abs(dy);
  yaw+=dx*0.005; pitch=Math.min(1.4,Math.max(-1.4,pitch+dy*0.005));
});
function endPointer(e){
  pointers.delete(e.pointerId); if(pointers.size<2)pinchD=0;
  if(pointers.size===0){dragging=false;
    if(moved<6){const r=cv.getBoundingClientRect();pick(e.clientX-r.left,e.clientY-r.top);}
  }
}
cv.addEventListener('pointerup',endPointer);
cv.addEventListener('pointercancel',endPointer);
cv.addEventListener('wheel',e=>{e.preventDefault();zoom=Math.min(3.5,Math.max(0.35,zoom*Math.exp(-e.deltaY*0.001)));},{passive:false});
function pick(mx,my){
  let best=null,bd=22;
  for(const n of nodes){if(!visNode(n)||n._sx===undefined)continue;const d=Math.hypot(n._sx-mx,n._sy-my);if(d<bd){bd=d;best=n;}}
  selected=best;
  if(best)showDetail(best); else detailEl.textContent='';
}
async function showDetail(n){
  detailEl.textContent='';
  const t=document.createElement('div');t.className='t';
  const m=document.createElement('div');m.className='m';
  if(n.kind==='entity'){
    t.textContent='Entity: '+n.label;
    m.textContent='appears in '+n.df+(n.df===1?' memory':' memories')+' · '+n.degree+(n.degree===1?' link':' links');
  }else{
    t.textContent=n.text||n.label||'';
    m.textContent=[n.id,n.project||'',n.host||'',n.agent||'',n.status||'','rev '+(n.rev??'?'),(n.valid_from||'?')+' → '+(n.valid_until||'∞')].filter(Boolean).join(' · ');
    try{
      const r=await fetch('/memories/'+encodeURIComponent(n.id),{headers:headers()});
      if(r.ok){const d=(await r.json()).result;t.textContent=d.memory||t.textContent;}
    }catch(_){}
    const a=document.createElement('a');a.href='/ui/graph?id='+encodeURIComponent(n.id);a.textContent='View chain (lineage)';a.style.marginTop='6px';a.style.display='inline-block';
    detailEl.append(t,m,a);return;
  }
  detailEl.append(t,m);
}
async function load(){
  showStatus('Loading graph…');
  try{
    const r=await fetch('/graph/data?user_id='+encodeURIComponent(uidEl.value.trim()||(window.Mem0UI?window.Mem0UI.getUser():'me'))+'&include_superseded=true',{headers:headers()});
    const txt=await r.text(); let data; try{data=JSON.parse(txt);}catch(e){data={detail:txt};}
    if(!r.ok)throw new Error(r.status+': '+(data.detail||txt));
    const g=data.result;
    nodes=g.nodes; edges=g.edges; clusters=g.clusters; byId=new Map(nodes.map(n=>[n.id,n])); selected=null; detailEl.textContent='';
    projAnchor={}; clusters.forEach((c,i)=>{projAnchor[c.label]=dirOf(c.label,230);});
    for(const n of nodes){
      const a=projAnchor[n.project||'(no project)']||[0,0,0];
      const off=dirOf(n.id, n.kind==='memory'?60:170);
      n.x=a[0]+off[0]; n.y=a[1]+off[1]; n.z=a[2]+off[2]; n.vx=0;n.vy=0;n.vz=0;
    }
    const mems=nodes.filter(n=>n.kind==='memory').length;
    const ents=nodes.length-mems;
    const temps=edges.filter(e=>e.type==='supersedes').length;
    showStatus(mems+(mems===1?' memory':' memories')+' · '+ents+(ents===1?' entity':' entities')+' · '+temps+(temps===1?' temporal edge':' temporal edges'));
    wakeSim();
    for(let i=0;i<90;i++){if(step()<0.03){settled=true;break;}settleBudget--;}
  }catch(e){showStatus('Error: '+e.message);}
}
document.getElementById('reload').addEventListener('click',()=>{if(document.activeElement)document.activeElement.blur();load();});
for(const tid of ['t-temp','t-ent','t-sup','t-dist'])document.getElementById(tid).addEventListener('change',()=>{wakeSim();});
function setZoom(z){zoom=Math.min(3.5,Math.max(0.35,z));}
document.getElementById('zin').addEventListener('click',()=>setZoom(zoom*1.25));
document.getElementById('zout').addEventListener('click',()=>setZoom(zoom/1.25));
document.getElementById('zreset').addEventListener('click',()=>{yaw=0.4;pitch=-0.35;setZoom(1);});
try{const ro=new ResizeObserver(()=>{resize();});ro.observe(document.getElementById('map-body'));}catch(_){}
document.getElementById('fsbtn').addEventListener('click',()=>{const f=document.getElementById('map-frame');if(document.fullscreenElement)document.exitFullscreen();else if(f.requestFullscreen)f.requestFullscreen();});
async function applyFocusParam(){const fid=new URLSearchParams(location.search).get('focus');if(!fid)return;for(let tries=0;tries<40&&!byId.has(fid);tries++)await new Promise(r=>setTimeout(r,150));const n=byId.get(fid);if(n){selected=n;showDetail(n);}}
applyFocusParam();
resize(); load(); requestAnimationFrame(frame);
