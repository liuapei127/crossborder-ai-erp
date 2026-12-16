// V2.14 终版的 SVG 绘制函数。只接受组件提供的数值、调色板和转义后的文本。
// 每次绘制独立计算尺寸和渐变 ID，不共享原型中的页面状态或事件处理器。
const esc = value => String(value).replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';')
const sum = (list, read) => list.reduce((n, item) => n + read(item), 0)
const round = n => Math.round(n * 100) / 100
const pct = (n, d) => (100*n/d).toFixed(2) + '%'
const colors=['#5653d9','#0b9988','#dc921e','#db4668','#7799dd','#8e66c6','#4183a6','#bf6551']
const [indigo,teal,amber,rose,blue]=colors
const ticks=n=>Array.from({length:n},(_,i)=>i)
const nfmt=n=>Number(n.toFixed(2)).toLocaleString('en-US')
const signed=n=>(n>0?'+':'')+n.toFixed(2)
const tip=(title,rows=[])=>[title,...rows.map(([k,v])=>k+'　'+v)].join('\n')
const attr=t=>`data-vtip="${esc(t)}" aria-label="${esc(t.replaceAll('\n','，'))}" tabindex="0"`
const line=(x1,y1,x2,y2,col='#e2e7f1',dash='')=>`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${col}" stroke-dasharray="${dash}" />`
const label=(x,y,v,anchor='middle',color='#64738d',weight=450)=>`<text x="${x}" y="${y}" text-anchor="${anchor}" fill="${color}" font-weight="${weight}">${esc(v)}</text>`
const rect=(x,y,w,h,c,r=0,t='')=>`<rect x="${x}" y="${y}" width="${Math.max(0,w)}" height="${Math.max(0,h)}" rx="${r}" fill="${c}" ${t?attr(t):''}/>`
const legend=items=>'<div class="vzLegend">'+items.map(([name,c,style=''])=>`<span><i class="${style}" style="--swatch:${c}"></i>${esc(name)}</span>`).join('')+'</div>'
const empty=msg=>'<div class="vzEmpty">'+esc(msg)+'</div>'
const curve=p=>p.map(([x,y],i)=>{if(!i)return 'M'+x+' '+y;const [a,b]=p[i-1],k=(a+x)/2;return 'C'+k+' '+b+' '+k+' '+y+' '+x+' '+y}).join(' ')
const nice=(v,n=4)=>{const u=Math.max(v,1)/n,p=10**Math.floor(Math.log10(u));return ([1,1.25,1.5,2,2.5,3,4,5,6,7.5,8,10].find(a=>a*p>=u)||10)*p*n}

export function renderPlot(spec, width, uid) {
 const plot = (name, draw) => {
   const [h, markup] = draw(width, uid)
   return '<svg viewBox="0 0 '+width+' '+h+'" width="100%" height="'+h+'" role="img" aria-label="'+esc(name)+'">'+markup+'</svg>'
 }
 function trend(rows,series,unit,right,describe){
  if(!rows.length)return empty('当前无明细')
  return legend(series.map(x=>[x.name,x.c,x.bar?'':'stroke']))+plot(unit+' '+series.map(x=>x.name).join(' · '),(w,id)=>{
   const h=214,l=w<370?40:51,r=w-(right?40:14),top=26,b=186,N=rows.length,step=(r-l)/N
   const leftMax=nice(Math.max(0,...series.filter(x=>!x.right).flatMap(s=>rows.map(s.get))))
   const peak=Math.max(0,...series.filter(x=>x.right).flatMap(s=>rows.map(s.get)))
   const rightMaxRaw=right==='%'&&peak<=(spec.tacos?3:60)?(spec.tacos?3:60):nice(peak)
   const rightMax=right==='单'?Math.ceil(rightMaxRaw/4)*4:rightMaxRaw
   const x=i=>l+step*(i+.5),y=(v,right)=>b-(b-top)*v/(right?rightMax:leftMax)
   let a=label(l,11,unit,'start')+(right?label(r,11,right,'end'):'')
   for(let i=0;i<=4;i++){
    const yp=b-(b-top)*i/4
    a+=line(l,yp,r,yp,'#e2e7f0',i?'4 4':'')+label(l-7,yp+4,nfmt(leftMax*i/4),'end')
    if(right)a+=label(r+6,yp+4,nfmt(rightMax*i/4)+(right==='%'?'%':''),'start')
   }
   const bars=series.filter(s=>s.bar)
   series.forEach((s,j)=>{
    const points=rows.map((o,i)=>s.get(o)==null?null:[x(i),y(s.get(o),s.right)])
    if(s.bar){
     const width=Math.min(step*.28,20)
     points.forEach((p,i)=>{if(p)a+=rect(p[0]+(bars.indexOf(s)-1)*(width+1.5)+.75,p[1],width,b-p[1],s.c,3)})
    }else{
     let path=[]
     for(const p of [...points,null]){
      if(p){path.push(p);continue}
      if(!path.length)continue
      if(s.area)a+=`<defs><linearGradient id="${id}g${j}" x1="0" x2="0" y1="0" y2="1"><stop stop-color="${s.c}" stop-opacity=".17"/><stop offset="1" stop-color="${s.c}" stop-opacity=".01"/></linearGradient></defs><path fill="url(#${id}g${j})" d="${curve(path)}L${path.at(-1)[0]} ${b}H${path[0][0]}Z"/>`
      a+=`<path d="${curve(path)}" stroke="${s.c}" fill="none" stroke-width="2.5"/>`+path.map(([x,y])=>`<circle cx="${x}" cy="${y}" r="3.6" fill="${s.c}" stroke="white" stroke-width="1.5"/>`).join('')
      path=[]
     }
    }
   })
   rows.forEach((d,i)=>{if(i%Math.max(1,Math.ceil(35/step))===0)a+=label(x(i),207,d.date.slice(-5).replace('-','/'))
    a+=rect(l+step*i,top-5,step,b-top+10,'transparent',0,describe(d))})
   return [h,a]
  })
 }
 // Shared horizontal scale, with a signed axis for negative SKU margins.
 function horizontal(rows,keys,mode,format,unit,desc){
  if(!rows.length)return empty('当前范围没有可用明细')
  return legend(keys)+plot(unit,(w)=>{
   const stacked=mode==='stack',group=mode==='group'
   const band=Math.max(group?(unit==='天'?34:48):39,148/rows.length),h=band*rows.length+39
   const names=Math.max(...rows.map(d=>d.name.length))
   const l=Math.min(w*.36,Math.max(48,names*12+8)),end=w-(group||stacked?16:52),ticksN=w<370?3:4
   const values=rows.flatMap(x=>stacked?[sum(x.v,v=>v)]:x.v),hi=nice(Math.max(...values,0),ticksN),lo=Math.min(...values,0)<0?-nice(-Math.min(...values),1):0
   const x=n=>l+(end-l)*(n-lo)/(hi-lo)
   let a=''
   for(const v of [...(lo<0?[lo]:[]),...ticks(ticksN+1).map(i=>hi*i/ticksN)]){
    a+=line(x(v),6,x(v),h-30,v===0?'#bfcbde':'#e3e8f3','3 3')+label(x(v),h-10,nfmt(v)+(unit==='%'?'%':''))}
   rows.forEach((d,i)=>{
    const mid=i*band+band/2+5
    a+=label(l-9,mid+4,d.name,'end','#435473',550);if(d.v.every(v=>v==null))a+=label(l+10,mid+4,'暂无数据','start')
    let start=0
    d.v.forEach((v,j)=>{
     const height=group?11:17,y=mid-height/2+(group?(j-(d.v.length-1)/2)*15:0)
     if(v==null)return
     a+=rect(x(start+Math.min(v,0)),y,Math.abs(x(v)-x(0)),height,d.c||keys[j][1],stacked?1:3)
     if(stacked)start+=v
     if(!group&&!stacked)a+=label(x(v)+6,mid+4,format(v),'start','#344361',600)
    })
    a+=rect(0,mid-band/2,w,band,'transparent',0,desc?desc(d):tip(d.name,keys.map(([k],j)=>[k,format(d.v[j])])))
   })
   return [h,a]
  })
 }
 function vertical(data,kind){
  const doc=kind==='doc',bridge=kind==='bridge'
  return plot(doc?'可售天数':bridge?'贡献利润桥':'资金收支',(w)=>{
   const h=222,l=doc?34:43,r=w-5,step=(r-l)/data.length,b=190,top=23
   let running=0
   const bars=data.map(([name,v,c,t],i)=>{
    let from=bridge&&i<data.length-1?running:0
    running=round(from+v);return {name,v,c,t,from,to:running}
   })
   const vals=bars.flatMap(d=>[d.from,d.to]),max=Math.max(0,...vals),min=Math.min(0,...vals)
   let gridVals
   if(doc)gridVals=max>120?[0,7,30,90,180,Math.max(320,Math.ceil(max/50)*50)]:[0,7,15,30,60,Math.max(90,Math.ceil(max/10)*10)]
   else{
    const step=nice(Math.max(Math.abs(min),max))/4
    gridVals=Array.from({length:Math.max(1,Math.ceil(max/step))-Math.floor(min/step)+1},(_,i)=>(i+Math.floor(min/step))*step)
   }
   const transform=doc?Math.sqrt:x=>x
   const y=v=>b-(b-top)*(transform(v)-transform(gridVals[0]))/(transform(gridVals.at(-1))-transform(gridVals[0]))
   let a=gridVals.map(n=>line(l,y(n),r,y(n),n===0?'#a3b2c8':'#e2e7f1',n?'4 4':'')+label(l-6,y(n)+4,nfmt(n),'end',doc&&n===7?rose:'#65748c')).join('')
   bars.forEach(({name,v,c,t,from,to},i)=>{
    const x=l+step*(i+.5),width=Math.min(step*.53,65),a0=y(from),a1=y(to),pos=Math.min(a0,a1)
    if(bridge&&i)a+=line(x-step+width/2,y(bars[i-1].to),x-width/2,y(bars[i-1].to),'#8694b0','4 3')
    a+=rect(x-width/2,pos,width,Math.abs(a0-a1),c,bridge?2:5)
    a+=label(x,doc&&Math.abs(pos-y(7))<16?Math.min(pos,y(7))-8:(v<0&&a1<b-12)?a1+14:pos-7,doc?v.toFixed(1):signed(v),'middle',c,670)+label(x,b+21,name,'middle','#425477',550)
    a+=rect(l+i*step,0,step,b+27,'transparent',0,t)
   })
   if(doc)a+='<g pointer-events="none">'+line(l,y(7),r,y(7),rose,'6 4')+'</g>'
   return [h,a]
  })
 }


 const {kind, rows, labels, unit = ''} = spec
 if (!rows.length) return empty('当前授权范围内暂无数据')
 const keys = labels.map((name,i) => [name,colors[spec.palette?.[i] ?? i % colors.length]])
 const format = n => n == null ? '待确认' : nfmt(n) + unit
 const normalized = rows.map(d => ({ ...d, c:colors[d.color], date:d.name, v:d.v.map(v=>v==null||!Number.isFinite(+v)?null:+v) }))
 const describe = d => d.hint || tip(d.name, keys.map(([label],i)=>[label,format(d.v[i])]))
 if(kind==='trend') {
   const series = keys.map(([name,c],i)=>({name,c,bar:!!spec.bars&&i<2,area:!spec.bars,right:i===keys.length-1,get:d=>d.v[i]}))
   return trend(normalized,series,unit,spec.right,describe)
 }
 if(['doc','bridge','cash'].includes(kind)){
   const data = normalized.filter(d=>d.v[0]!=null).map(d=>[d.name,d.v[0],d.c||indigo,describe(d)])
   if(!data.length)return empty('暂无可计算数据')
   return legend(keys)+vertical(data,kind)
 }
 return horizontal(normalized,keys,kind,format,unit,describe)
}
