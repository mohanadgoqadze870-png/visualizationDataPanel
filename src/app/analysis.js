const $=s=>document.querySelector(s);
function el(tag,text='',cls=''){const e=document.createElement(tag);if(text!==''&&text!=null)e.textContent=text;if(cls)e.className=cls;return e}

const pagesMeta=[
 ['research','01','个股研究','行情 · 财报 · 预期 · 估值 · 同业'],
 ['institutional','02','机构与高管','13F 持仓 · Form 4 监控'],
 ['sentiment-macro','03','情绪与宏观','FinBERT 舆情 · FRED 宏观'],
 ['backtest','04','策略回测','均线择时 · 回撤与成本'],
 ['portfolio','05','组合风险','相关性 · 风险平价 · HRP']
];
const titles=Object.fromEntries(pagesMeta.map(([id,,name])=>[id,name]));
const hashAliases={
 research:'research',
 valuation:'research',
 peers:'research',
 institutional:'institutional',
 'sentiment-macro':'sentiment-macro',
 sentiment:'sentiment-macro',
 macro:'sentiment-macro',
 backtest:'backtest',
 portfolio:'portfolio'
};

const url=new URLSearchParams(location.search);
const valid=s=>/^[A-Z][A-Z0-9.-]{0,9}$/.test(s||'');
let symbol=valid(url.get('symbol'))?url.get('symbol'):'NVDA';
const rawHash=location.hash.slice(1);
let tab=hashAliases[rawHash]||'research';
let seq=0, charts=[];
const cache=new Map();
let panelToken='';

const keyFields=[
 ['OLLAMA_API_KEY','AI API Key（OpenAI 兼容接口）','云端调用 AI 解读摘要（非本地部署），留空则静默降级',''],
 ['OLLAMA_BASE_URL','AI Base URL（OpenAI 兼容地址）','默认 https://ollama.com/v1，可替换为任意 OpenAI 兼容云端地址',''],
 ['OLLAMA_MODEL','AI 模型名称','默认 glm-5.3-flash',''],
 ['FMP_API_KEY','FMP API Key','可选 · 财报扩展数据（免费层约 250 次/天）','https://site.financialmodelingprep.com/developer/docs/dashboard'],
 ['FRED_API_KEY','FRED API Key','可选 · 美国宏观利率/通胀/就业/GDP','https://fred.stlouisfed.org/docs/api/api_key.html'],
 ['SEC_USER_AGENT','SEC 联系信息','免 Key · 填英文名称与邮箱，访问 SEC 申报时发送','']
];
let aiConfig={base_url:'https://ollama.com/v1',model:'glm-5.3-flash'};
let enabledKeys={};

// Watchlist (persisted in localStorage)
const WATCH_KEY='vdp_watchlist_v1';
const defaultWatch=['NVDA','AAPL','MSFT','AMZN','META'];
function loadWatchlist(){
 try{
  const raw=JSON.parse(localStorage.getItem(WATCH_KEY)||'null');
  if(Array.isArray(raw)&&raw.length)return [...new Set(raw.filter(valid))].slice(0,12);
 }catch{}
 return [...defaultWatch];
}
let watchlist=loadWatchlist();
function saveWatchlist(){
 try{localStorage.setItem(WATCH_KEY,JSON.stringify(watchlist))}catch{}
 if(panelToken){
  postJson('/watchlist',{symbols:watchlist},panelToken).catch(()=>{});
 }
}

async function syncWatchlistFromServer(){
 try{
  const r=await fetch('/watchlist');
  if(!r.ok)return;
  const data=await r.json();
  if(Array.isArray(data.symbols)&&data.symbols.length){
   watchlist=[...new Set(data.symbols.filter(valid))];
   try{localStorage.setItem(WATCH_KEY,JSON.stringify(watchlist))}catch{}
   renderWatchlist();
  }
 }catch{}
}

const options={
 window:'5/15',
 fee_bps:'10',
 growth:8,
 discount:10,
 terminal:2.5,
 method:'risk',
 symbols:[...new Set([symbol,...watchlist])].slice(0,4).join(',')
};
function portfolioSymbols(){
 return [...new Set(String(options.symbols||'').split(',').map(x=>x.trim().toUpperCase()).filter(valid))].slice(0,6);
}
function clearWorkspaceForMessage(msg){
 seq++;
 for(const chart of charts)chart.dispose();
 charts=[];
 $('#sections').replaceChildren();
 $('#takeaway').replaceChildren();
 $('#takeaway').className='takeaway';
 $('#period').textContent='';
 $('#computedAt').textContent='';
 $('#refs').replaceChildren();
 setSubnav([]);
 $('#workspace').hidden=true;
 $('#message2').className='';
 $('#message2').textContent=msg;
}
function setPortfolioSymbols(list,autoRun=true){
 const next=[...new Set(list.map(x=>x.trim().toUpperCase()).filter(valid))].slice(0,6);
 options.symbols=next.join(',');
 renderPortfolioBar();
 if(next.length<2){
  if(tab==='portfolio'){
   clearWorkspaceForMessage('当前仅选了 '+next.length+' 只股票，请在右侧搜索框再添加至少 '+(2-next.length)+' 只即可自动计算组合风险。');
  }
  return;
 }
 if(!autoRun)return;
 run();
}

const colors=['#0b6b5c','#4f6fa8','#cf8c36','#7d5fa0','#378b9c','#b54234'];
const fmt=(x,s='',p=2)=>Number.isFinite(x)?x.toLocaleString('zh-CN',{minimumFractionDigits:p,maximumFractionDigits:p})+s:'—';
const pct=(x,p=2)=>fmt(x,'%',p);
const signed=(x,s='',p=2)=>Number.isFinite(x)?(x>0?'+':'')+fmt(x,s,p):'—';
const signedPct=(x,p=2)=>signed(x,'%',p);
const tone=x=>x>0.005?'up':x<-0.005?'down':'';
const money=x=>Number.isFinite(x)?'$'+fmt(x):'—';
const parseNum=v=>{
 if(typeof v==='number')return Number.isFinite(v)?v:null;
 if(typeof v!=='string')return null;
 const n=Number(v.replace(/[$,%\s,]/g,''));
 return Number.isFinite(n)?n:null;
};

function link(title,href,cls=''){
 const a=el('a',title+' ↗',cls);
 a.href=href;a.target='_blank';a.rel='noopener noreferrer';
 return a;
}

function renderTakeaway({tone:t='',pill='现实解读',headline='',body='',tags=[]}){
 const box=$('#takeaway');
 box.className='takeaway'+(t?' tone-'+t:'');
 box.replaceChildren();
 const top=el('div','','takeaway-top');
 top.append(el('span',pill,'takeaway-pill'),el('strong',headline,'takeaway-headline'));
 box.append(top);
 if(body)box.append(el('p',body,'takeaway-body'));
 if(tags.length){
  const row=el('div','','takeaway-tags');
  for(const item of tags)row.append(el('span',item.text,'fact-chip'+(item.kind?' '+item.kind:'')));
  box.append(row);
 }
}

function createSection(id,kicker,title,desc=''){
 const sec=el('section','','section-block');
 if(id)sec.id=id;
 const head=el('div','','section-header');
 const left=el('div','','section-title-group');
 if(kicker)left.append(el('span',kicker,'section-kicker'));
 left.append(el('h3',title));
 if(desc)left.append(el('span',desc,'section-desc'));
 head.append(left);
 sec.append(head);
 $('#sections').append(sec);
 return {sec,head};
}

function kpiGrid(parent,items){
 const grid=el('div','','kpi-grid');
 for(const item of items){
  const box=el('div','','metric');
  const head=el('div','','metric-head');
  head.append(el('span',item.label,'metric-label'));
  if(item.tip){
   const q=el('span','?','tip');
   q.tabIndex=0;q.dataset.tip=item.tip;q.setAttribute('aria-label',item.label+'说明：'+item.tip);
   head.append(q);
  }
  const val=el('strong',item.value,item.valTone||'');
  const foot=el('em');
  if(item.delta)foot.append(el('span',item.delta,'delta-pill '+(item.deltaTone||'neutral')));
  if(item.sub)foot.append(el('span',item.sub));
  box.append(head,val,foot);
  grid.append(box);
 }
 parent.append(grid);
 return grid;
}

function panel(title,sub='',parent){
 const box=el('div','','panel');
 const head=el('div','','panel-head');
 head.append(el('h3',title));
 if(sub)head.append(el('span',sub,'panel-sub'));
 box.append(head);
 parent.append(box);
 return box;
}

function plot(parent,title,option,short=false,sub=''){
 const box=panel(title,sub,parent);
 const node=el('div','',short?'chart short':'chart');
 box.append(node);
 node.setAttribute('role','img');node.setAttribute('aria-label',title);
 const chart=echarts.init(node,null,{renderer:'canvas'});
 chart.setOption({
  animation:false,
  color:colors,
  textStyle:{fontFamily:'"PingFang SC",-apple-system,sans-serif',color:'#566d70'},
  tooltip:{trigger:'axis',confine:true,renderMode:'richText',valueFormatter:v=>fmt(v)},
  ...option
 });
 charts.push(chart);
 return box;
}

const baseGrid={top:50,bottom:14,left:8,right:28,containLabel:true};
const baseAxis={axisLine:{show:false},axisTick:{show:false},axisLabel:{hideOverlap:true,fontSize:11,color:'#566d70'}};

function graph(parent,title,labels,lines,opts={}){
 const {unit='',color=colors,short=false,sub='',refLine=null,yMin=null,yMax=null,markers=null,connectNulls=false,showSymbol=false}=opts;
 const multi=lines.length>1;
 const series=lines.map(([name,data],i)=>{
  const s={
   type:'line',
   name,
   data,
   connectNulls,
   showSymbol,
   symbolSize:showSymbol?5:4,
   smooth:false,
   lineStyle:{width:i?2:2.6,type:i?'dashed':'solid'},
   areaStyle:i?undefined:{opacity:.08}
  };
  if(i===0&&refLine){
   s.markLine={
    silent:true,
    symbol:['none','none'],
    lineStyle:{color:refLine.color||'#9bb0ac',type:'dashed',width:1.2},
    label:{formatter:refLine.label||'',position:'insideEndTop',color:refLine.color||'#566d70',fontSize:11},
    data:[{yAxis:refLine.y}]
   };
  }
  if(i===0&&markers&&markers.length){
   s.markPoint={symbol:'circle',symbolSize:8,label:{show:false},data:markers};
  }
  return s;
 });
 plot(parent,title,{
  color,
  grid:{...baseGrid,top:multi?48:24},
  legend:{show:multi,left:0,top:4,itemWidth:16,textStyle:{fontSize:12,color:'#2c4447'}},
  tooltip:{trigger:'axis',confine:true,renderMode:'richText',valueFormatter:v=>Number.isFinite(v)?fmt(v,unit):'—'},
  xAxis:{
   ...baseAxis,
   type:'category',
   data:labels,
   boundaryGap:false,
   axisLabel:{...baseAxis.axisLabel,showMinLabel:true,showMaxLabel:true,formatter:v=>v.length===10?v.slice(5):v}
  },
  yAxis:{
   ...baseAxis,
   type:'value',
   scale:true,
   min:yMin,
   max:yMax,
   axisLabel:{...baseAxis.axisLabel,formatter:v=>v.toLocaleString('zh-CN')+unit},
   splitLine:{lineStyle:{color:'#e8efed',type:'dashed'}}
  },
  series
 },short,sub);
}

function bars(parent,title,labels,sets,opts={}){
 const {unit='',sub='',refZero=false,horizontal=false}=opts;
 const rotate=!horizontal&&(labels.length>6||labels.some(l=>String(l).length>7));
 if(horizontal){
  plot(parent,title,{
   grid:{top:14,bottom:18,left:10,right:24,containLabel:true},
   tooltip:{trigger:'axis',axisPointer:{type:'shadow'},confine:true,renderMode:'richText',valueFormatter:v=>Number.isFinite(v)?fmt(v,unit):'—'},
   xAxis:{...baseAxis,type:'value',axisLabel:{...baseAxis.axisLabel,formatter:'{value}'+unit},splitLine:{lineStyle:{color:'#e9f0ee',type:'dashed'}}},
   yAxis:{...baseAxis,type:'category',inverse:true,data:labels,axisLabel:{...baseAxis.axisLabel,width:170,overflow:'truncate'}},
   series:sets.map(([name,data])=>({type:'bar',name,data,barMaxWidth:20,itemStyle:{borderRadius:[0,5,5,0]}}))
  },false,sub);
  return;
 }
 plot(parent,title,{
  grid:{...baseGrid,top:sets.length>1?48:26},
  legend:{show:sets.length>1,left:0,top:4,textStyle:{fontSize:12,color:'#2c4447'}},
  tooltip:{trigger:'axis',axisPointer:{type:'shadow'},confine:true,renderMode:'richText',valueFormatter:v=>Number.isFinite(v)?fmt(v,unit):'—'},
  xAxis:{...baseAxis,type:'category',data:labels,axisLabel:{...baseAxis.axisLabel,interval:0,rotate:rotate?22:0}},
  yAxis:{...baseAxis,type:'value',axisLabel:{...baseAxis.axisLabel,formatter:'{value}'+unit},splitLine:{lineStyle:{color:'#e9f0ee',type:'dashed'}}},
  series:sets.map(([name,data],idx)=>({
   type:'bar',
   name,
   data,
   barMaxWidth:44,
   itemStyle:{borderRadius:[5,5,0,0]},
   markLine:idx===0&&refZero?{silent:true,symbol:['none','none'],lineStyle:{color:'#9fb2ae',type:'solid',width:1},data:[{yAxis:0}]}:undefined
  }))
 },false,sub);
}

function donut(parent,title,names,vals,palette=colors,sub=''){
 plot(parent,title,{
  color:palette,
  tooltip:{trigger:'item',renderMode:'richText',confine:true,formatter:p=>p.name+' · '+fmt(p.percent,'%',1)},
  legend:{bottom:6,left:'center',textStyle:{fontSize:12,color:'#2c4447'}},
  series:[{
   type:'pie',
   radius:['48%','72%'],
   center:['50%','43%'],
   label:{show:false},
   itemStyle:{borderColor:'#fff',borderWidth:2.5},
   data:names.map((name,i)=>({name,value:vals[i]}))
  }]
 },false,sub);
}

function table(parent,title,columns,rows,{sub='',tableCls='',initialLimit=0}={}){
 const b=panel(title,sub,parent);
 const wrap=el('div','','scroll');
 const t=el('table','',tableCls);
 const h=t.createTHead().insertRow();
 columns.forEach(c=>h.append(el('th',c)));
 const body=t.createTBody();
 function draw(full){
  body.replaceChildren();
  const slice=initialLimit&&!full?rows.slice(0,initialLimit):rows;
  for(const r of slice){
   const isObj=r&&!Array.isArray(r);
   const cells=isObj?r.cells:r;
   const tr=body.insertRow();
   if(isObj&&r.cls)tr.className=r.cls;
   for(const v of cells){
    const td=el('td');
    if(v&&typeof v==='object'&&v.nodeType){td.append(v)}
    else if(v&&typeof v==='object'&&'text' in v){
     td.textContent=v.text;
     if(v.cls)td.className=v.cls;
     if(v.badge)td.append(el('span',v.badge,'inline-badge'+(v.badgeCls?' '+v.badgeCls:'')));
    }else td.textContent=v??'—';
    tr.append(td);
   }
  }
 }
 draw(false);
 wrap.append(t);b.append(wrap);
 if(initialLimit&&rows.length>initialLimit){
  let full=false;
  const more=el('button','展开全部（共 '+rows.length+' 条）↓','more');
  more.type='button';
  more.onclick=()=>{full=!full;draw(full);more.textContent=full?'收起至前 '+initialLimit+' 条 ↑':'展开全部（共 '+rows.length+' 条）↓'};
  b.append(more);
 }
 return b;
}

function progressCell(val,cls=''){
 const wrap=el('span','','bar-wrap');
 const p=el('progress','',cls);
 p.max=100;p.value=Number.isFinite(val)?Math.max(0,Math.min(100,val)):0;
 wrap.append(p,el('span',pct(val)));
 return wrap;
}

function renderMethod(items){
 const box=$('#methodology');
 box.replaceChildren();
 for(const [heading,text] of items){
  const card=el('div','','method-card');
  card.append(el('h4',heading),el('p',text));
  box.append(card);
 }
}

let subnavIds=[];
function syncSubnavActive(){
 if(!subnavIds.length)return;
 let current=subnavIds[0];
 for(const id of subnavIds){
  const node=document.getElementById(id);
  if(node&&node.getBoundingClientRect().top<=150)current=id;
 }
 for(const a of document.querySelectorAll('#subnav a')){
  if(a.dataset.target===current)a.setAttribute('aria-current','location');
  else a.removeAttribute('aria-current');
 }
}
window.addEventListener('scroll',syncSubnavActive,{passive:true});

function setSubnav(items){
 const nav=$('#subnav');
 nav.replaceChildren();
 subnavIds=[];
 if(!items||!items.length){nav.hidden=true;return}
 nav.hidden=false;
 const linksWrap=el('div','','subnav-links');
 linksWrap.append(el('span','页内分区','subnav-label'));
 items.forEach(([id,label],idx)=>{
  subnavIds.push(id);
  const a=el('a',label);
  a.href='#'+id;
  a.dataset.target=id;
  if(idx===0)a.setAttribute('aria-current','location');
  a.onclick=e=>{
   e.preventDefault();
   const target=document.getElementById(id);
   if(target)target.scrollIntoView({behavior:'smooth',block:'start'});
   for(const elA of linksWrap.querySelectorAll('a')){
    if(elA===a)elA.setAttribute('aria-current','location');
    else elA.removeAttribute('aria-current');
   }
  };
  linksWrap.append(a);
 });
 const topBtn=el('button','↑ 顶部','subnav-top');
 topBtn.type='button';
 topBtn.onclick=()=>window.scrollTo({top:0,behavior:'smooth'});
 nav.append(linksWrap,topBtn);
 requestAnimationFrame(syncSubnavActive);
}

function inferPositionEvents(d){
 if(Array.isArray(d.events))return d.events;
 const events=[];
 let prevHeld=false;
 for(let i=1;i<d.dates.length;i++){
  const sRet=Math.abs(d.strategy[i]/d.strategy[i-1]-1);
  const bRet=Math.abs(d.benchmark[i]/d.benchmark[i-1]-1);
  const held=sRet>1e-6||(bRet<1e-6&&prevHeld);
  if(held!==prevHeld){
   events.push({date:d.dates[i-1],action:held?'全仓买入（推算）':'平仓转现金（推算）',price:null,weight:held?100:0});
   prevHeld=held;
  }
 }
 return events;
}

function dcfCalc(fcf,gPct,rPct,tPct){
 if(!Number.isFinite(fcf)||fcf<=0||rPct<=tPct)return null;
 const g=gPct/100,r=rPct/100,t=tPct/100;
 let pv=0,lastPv=0;
 for(let n=1;n<=5;n++){
  lastPv=fcf*Math.pow(1+g,n)/Math.pow(1+r,n);
  pv+=lastPv;
 }
 return pv+lastPv*(1+t)/(r-t);
}

// =========================================================================
// Reusable Section Renderers
// =========================================================================

function renderValuationSection(sec,head,d,err){
 // Inline DCF params right inside section header
 const form=el('form','','inline-params');
 const addNum=(name,title,min,max)=>{
  const l=el('label',title),inp=el('input');
  inp.type='number';inp.step='0.1';inp.min=min;inp.max=max;inp.required=true;inp.name=name;inp.value=options[name];
  l.append(inp);form.append(l);
 };
 addNum('growth','5 年增速 %',-30,50);
 addNum('discount','折现率 %',3,30);
 addNum('terminal','永续增速 %',-5,8);
 const btn=el('button','重算估值','main');btn.type='submit';form.append(btn);
 form.onsubmit=e=>{
  e.preventDefault();
  for(const [k,v] of new FormData(e.target))options[k]=Number(v);
  cache.delete(cacheKey());
  run(true);
 };
 head.append(form);

 if(err||!d){
  sec.append(el('div',err||'当前标的无法计算简化 DCF 估值（可能自由现金流为负或缺失，未填估算值）。','empty-note'));
  return;
 }
 if(d.dcfAvailable===false||!Number.isFinite(d.value)){
  kpiGrid(sec,[
   {label:'DCF 情景估值',value:'不适用',valTone:'warn-val',delta:'自由现金流非正',deltaTone:'warn',sub:'绝不填估算值',tip:'永续增长 DCF 要求每股自由现金流为正；高资本开支或亏损期公司应结合 PE/PS 与同业倍数评估。'},
   {label:'最近收盘价',value:money(d.close),delta:'52 周 '+signedPct(d.change),deltaTone:tone(d.change)||'neutral',sub:'交易日 '+d.date,tip:'市场最近一个交易日未复权收盘价。'},
   {label:'自由现金流底座',value:money(d.fcf),valTone:Number.isFinite(d.fcf)&&d.fcf<0?'down':'',delta:'市盈率 '+fmt(d.pe,'×'),deltaTone:'neutral',sub:'预期 PE '+fmt(d.forward,'×')+' · PS '+fmt(d.ps,'×'),tip:'每股自由现金流（FCF/Share）为负通常源于高额资本开支或经营现金流承压。'},
   {label:'每股收益 (EPS)',value:money(d.eps),delta:'净利率 '+pct(d.margin),deltaTone:'neutral',sub:'ROE '+pct(d.roe),tip:'每股收益与盈利质量参考，可与下方同业横评交叉对照。'}
  ]);
  sec.append(el('div',(d.dcfReason||'每股自由现金流缺失或非正，未计算永续增长估值')+'（不适用简化 DCF 模型，请参考上方市盈率/市销率与下方同业对比）。','empty-note'));
  return;
 }
 const [g,r,t]=d.assumptions;
 const gap=(d.value/d.close-1)*100;
 const termShare=d.residual/d.value*100;
 const fiveYrPv=d.value-d.residual;
 const highTerm=termShare>=70;

 const impliedModelMult=d.fcf>0?(d.value/d.fcf):null;
 const impliedMktMult=d.fcf>0?(d.close/d.fcf):null;
 kpiGrid(sec,[
  {label:'模型估值 / 股',value:money(d.value),valTone:gap>5?'up':gap<-5?'down':'',delta:'较现价 '+signedPct(gap),deltaTone:gap>0?'up':gap<0?'down':'neutral',sub:'假设隐含 '+fmt(impliedModelMult,'×',1)+' FCF（现价 '+fmt(impliedMktMult,'×',1)+'）',tip:'未来 5 年预测每股自由现金流折现之和 + 第 5 年末永续终值折现。默认 8%/10%/2.5% 对应约 16× FCF 的保守基准，对高成长龙头自然偏低，请按自身预期调整上方增速与折现率。'},
  {label:'最近收盘价',value:money(d.close),delta:'52 周 '+signedPct(d.change),deltaTone:tone(d.change)||'neutral',sub:'交易日 '+d.date,tip:'市场最近一个交易日未复权收盘价，用于与模型估算结果进行现实对照。'},
  {label:'终值现值占比',value:pct(termShare,1),valTone:highTerm?'warn-val':'',delta:highTerm?'对远期假设高度敏感':'结构相对均衡',deltaTone:highTerm?'warn':'up',sub:'终值现值 '+money(d.residual)+' / 股',tip:'第 6 年起永续现金流折现占总估值的比重。现实投研中高于 70% 时，估值对折现率与永续增速极为敏感。'},
  {label:'自由现金流底座',value:money(d.fcf),delta:'市盈率 '+fmt(d.pe,'×'),deltaTone:'neutral',sub:'每股收益 EPS '+money(d.eps),tip:'模型起算的每股自由现金流（FCF/Share），对比 EPS 可观察盈利转为现金流的含金量。'}
 ]);

 const plots=el('div','','plots-grid');sec.append(plots);
 bars(plots,'未来 5 年每股自由现金流（美元）',[1,2,3,4,5].map(i=>'第 '+i+' 年'),[['预测现金流',d.flows],['折现后现值',d.present]],{sub:'按 '+fmt(g,'%',1)+' 年增速、'+fmt(r,'%',1)+' 折现'});
 donut(plots,'估值来源构成',['前 5 年现金流现值','永续终值现值'],[fiveYrPv,d.residual],['#0b6b5c','#4f6fa8'],'拆解近端可见性与远期假设占比');

 const gList=[-4,-2,0,2,4].map(delta=>Math.round((g+delta)*10)/10);
 const rList=[-2,-1,0,1,2].map(delta=>Math.round((r+delta)*10)/10);
 const matrixRows=gList.map(gv=>[
  '增速 '+fmt(gv,'%',1),
  ...rList.map(rv=>{
   const val=dcfCalc(d.fcf,gv,rv,t);
   const isNow=Math.abs(gv-g)<1e-6&&Math.abs(rv-r)<1e-6;
   if(val===null)return {text:'无效',cls:'muted-cell'+(isNow?' cell-now':'')};
   const diff=(val/d.close-1)*100;
   return {text:money(val)+' ('+signedPct(diff,0)+')',cls:(val>=d.close?'cell-up':'cell-down')+(isNow?' cell-now':'')};
  })
 ]);
 const mBox=table(sec,'DCF 敏感性矩阵（5 年增速 × 折现率）',['增速 \\ 折现率',...rList.map(rv=>fmt(rv,'%',1))],matrixRows,{sub:'固定永续增速 '+fmt(t,'%',1)+'，括号内为相对收盘价 '+money(d.close)+' 的涨跌空间',tableCls:'matrix'});
 const legend=el('div','','matrix-legend');
 const addLeg=(cls,txt)=>{const s=el('span');s.append(el('i','','legend-swatch '+cls),txt);legend.append(s)};
 addLeg('swatch-up','高于当前收盘价');addLeg('swatch-down','低于当前收盘价');addLeg('swatch-now','当前输入假设');
 mBox.append(legend);
}

function renderPeersSection(sec,d,err){
 if(err||!d){
  sec.append(el('div',err||'同业对比数据暂不可用。','empty-note'));
  return;
 }
 const a=d.rows[0],peersOnly=d.rows.slice(1),peerCount=peersOnly.length,names=d.rows.map(r=>r.symbol);
 const refLabel=peerCount===1?'单一同业 '+peersOnly[0].symbol+'（仅 1 家）':'同业中位数（'+peerCount+' 家）';
 const relText=(val,med,isPct=false)=>{
  if(!Number.isFinite(val)||!Number.isFinite(med))return {delta:'缺同业参照',deltaTone:'neutral'};
  if(isPct){const diff=val-med;return {delta:(diff>=0?'领先 +':'落后 ')+fmt(diff,' pct',1),deltaTone:diff>=0?'up':'down'}}
  if(med<=0)return {delta:refLabel+' '+fmt(med,'×'),deltaTone:'neutral'};
  const r=(val/med-1)*100;
  return {delta:(r<=0?'折价 ':'溢价 ')+fmt(Math.abs(r),'%',1),deltaTone:r<=0?'up':'warn'};
 };
 kpiGrid(sec,[
  {label:'市盈率 (PE)',value:fmt(a.pe,'×'),...relText(a.pe,d.median.pe,false),sub:refLabel+' '+fmt(d.median.pe,'×'),tip:'市值与过去 12 个月净利润之比；折价需结合增速与周期判断。'},
  {label:'市销率 (PS)',value:fmt(a.ps,'×'),...relText(a.ps,d.median.ps,false),sub:refLabel+' '+fmt(d.median.ps,'×'),tip:'市值与营业收入之比，适用于对比盈利波动或亏损同业。'},
  {label:'净利率',value:pct(a.margin),...relText(a.margin,d.median.margin,true),sub:refLabel+' '+pct(d.median.margin),tip:'净利润占营业收入的比例，反映定价权与成本控制能力。'},
  {label:'净资产收益率 (ROE)',value:pct(a.roe),...relText(a.roe,d.median.roe,true),sub:refLabel+' '+pct(d.median.roe),tip:'净利润与股东权益之比，衡量资本回报效率。'}
 ]);
 const plots=el('div','','plots-grid even');sec.append(plots);
 bars(plots,'市盈率对比（当前 vs 远期预期）',names,[['当前 PE',d.rows.map(r=>r.pe)],['预期 PE',d.rows.map(r=>r.forward)]],{unit:'×',sub:'亏损标的当前 PE 为空，不填 0'});
 bars(plots,'盈利质量对比（净利率 %）',names,[['净利率',d.rows.map(r=>r.margin)]],{unit:'%',sub:'对比各同业净利转化率',refZero:true});

 const rows=d.rows.map((r,idx)=>({
  cls:idx===0?'row-focus':'',
  cells:[
   idx===0?{text:r.symbol,badge:'当前标的'}:r.symbol,
   fmt(r.pe,'×'),fmt(r.forward,'×'),fmt(r.ps,'×'),
   {text:pct(r.margin),cls:Number.isFinite(r.margin)?(r.margin>0?'num-up':r.margin<0?'num-down':''):'muted-cell'},
   {text:pct(r.roe),cls:Number.isFinite(r.roe)?(r.roe>0?'num-up':r.roe<0?'num-down':''):'muted-cell'},
   {text:signedPct(r.change),cls:tone(r.change)?'num-'+tone(r.change):'muted-cell'}
  ]
 }));
 rows.push({
  cells:[
   {text:peerCount===1?'单一同业参照（仅 '+peersOnly[0].symbol+'，非多数中位数）':'同业中位数（'+peerCount+' 家，不含 '+a.symbol+'）',cls:'muted-cell'},
   fmt(d.median.pe,'×'),fmt(d.median.forward,'×'),fmt(d.median.ps,'×'),
   pct(d.median.margin),pct(d.median.roe),signedPct(d.median.change)
  ]
 });
 table(sec,'同业核心财务横评',['股票','当前市盈率','预期市盈率','市销率','净利率','ROE','52 周涨跌'],rows,{sub:peerCount===1?'当前仅抓取到 1 家有效可比同业（'+peersOnly[0].symbol+'），参照行仅作单股对照，样本有限':'中位数仅纳入有效观测值，缺失值显示为 —'});
}

function newsFreshness(rows){
 if(!Array.isArray(rows)||!rows.length)return null;
 let latestDate='',latestText='';
 for(const r of rows){
  const raw=String(r['发布时间']||'').trim();
  const m=/^(\d{4}-\d{2}-\d{2})/.exec(raw);
  if(!m)continue;
  if(!latestDate||m[1]>latestDate){latestDate=m[1];latestText=raw}
 }
 if(!latestDate)return null;
 const latestMs=Date.parse(latestDate+'T00:00:00Z');
 const now=new Date();
 const todayMs=Date.UTC(now.getUTCFullYear(),now.getUTCMonth(),now.getUTCDate());
 const lagDays=Math.max(0,Math.floor((todayMs-latestMs)/86400000));
 return {latestDate,latestText,lagDays,staleNews:lagDays>=7};
}

function renderSentimentSection(sec,d,err){
 if(err||!d){
  sec.append(el('div',err||'新闻情绪暂不可用。','empty-note'));
  return;
 }
 const names=Object.keys(d.counts),n=d.rows.length||1;
 const pos=d.counts['正面']||0,neg=d.counts['负面']||0,neu=d.counts['中性']||0;
 const net=(pos-neg)/n*100;
 const hasZh=d.rows.some(r=>r.zh);
 const fresh=newsFreshness(d.rows);
 const hasDirect=Number.isFinite(d.directCount);
 const directCnt=hasDirect?d.directCount:d.rows.length;
 const lowRel=hasDirect&&d.rows.length>=5&&(directCnt/d.rows.length)<0.4;

 const smallSample=d.rows.length<5;
 const sampleSub=fresh?.staleNews
  ?'最新 '+fresh.latestDate+'（已滞后 '+fresh.lagDays+' 天）'
  :lowRel
   ?'直接提及仅 '+directCnt+'/'+d.rows.length+' 条（泛板块占比高）'
   :smallSample
    ?'不足 5 条，占比易剧烈波动'
    :(hasDirect?'直接相关 '+directCnt+'/'+d.rows.length+' 条'+(fresh?' · 最新 '+fresh.latestDate:''):(fresh?'最新 '+fresh.latestDate+' · 最多 30 条英文标题':'最新最多 30 条英文标题'));
 kpiGrid(sec,[
  {label:'去重标题样本',value:d.rows.length+' 条',valTone:(smallSample||fresh?.staleNews||lowRel)?'warn-val':'',delta:fresh?.staleNews?'最新滞后 '+fresh.lagDays+' 天':lowRel?'相关标题 '+directCnt+'/'+d.rows.length:smallSample?'样本偏少参考性弱':'净情绪 '+signedPct(net,1),deltaTone:(smallSample||fresh?.staleNews||lowRel)?'warn':(net>=10?'up':net<=-10?'down':'neutral'),sub:sampleSub,tip:'净情绪 =（正面 − 负面）÷ 总条数；若直接提及当前标的的标题占比低于 40% 或最新新闻距今超 7 天，总情绪易被行业/旧闻稀释。'},
  {label:'正面情绪',value:pct(pos/n*100,1),valTone:pos>0?'up':'',delta:pos+' 条',deltaTone:'up',sub:'措辞偏积极或利好',tip:'FinBERT 判为 Positive 的英文新闻标题占比。'},
  {label:'负面情绪',value:pct(neg/n*100,1),valTone:neg>0?'down':'',delta:neg+' 条',deltaTone:'down',sub:'措辞偏风险或利空',tip:'FinBERT 判为 Negative 的英文新闻标题占比。'},
  {label:'中性陈述',value:pct(neu/n*100,1),delta:neu+' 条',deltaTone:'neutral',sub:'客观事实或常规公告',tip:'无明显褒贬倾向的客观报道占比。'}
 ]);

 const plots=el('div','','plots-grid single');sec.append(plots);
 const palette=['#0b7a5e','#b54234','#8fa3ad'];
 plot(plots,'标题情绪结构分布',{
  legend:{bottom:0,textStyle:{fontSize:12,color:'#2c4447'}},
  tooltip:{trigger:'item',renderMode:'richText',confine:true,formatter:p=>p.seriesName+'：'+p.value+' 条（'+pct(p.value/n*100,1)+'）'},
  grid:{top:8,bottom:34,right:4,left:4},
  xAxis:{type:'value',show:false,max:n},
  yAxis:{type:'category',show:false,data:['标题']},
  series:names.map((k,i)=>({
   type:'bar',name:k,color:palette[i],stack:'sum',barWidth:44,data:[d.counts[k]],
   itemStyle:{borderRadius:i===0?[6,0,0,6]:i===names.length-1?[0,6,6,0]:0},
   label:{show:d.counts[k]/n>.11,formatter:k+' '+d.counts[k]+' ('+fmt(d.counts[k]/n*100,'%',0)+')',color:'white',fontWeight:600,fontSize:12}
  }))
 },true,'正面 / 负面 / 中性条数占比');

 const box=panel('逐条核对 · 点击直达英文原文',hasZh?'模型按英文原文打分，下方附本地已有中文机译参考':'仅针对英文新闻标题推理，不包含正文与盘面预期差',sec);
 const filter=el('div','','options'),list=el('div'),pager=el('div','','pager-row');
 let pick='全部',page=0;
 const pageSize=6;
 function draw(){
  const rows=d.rows.filter(r=>pick==='全部'?true:pick==='直接相关'?Boolean(r.direct):pick===r.label);
  list.replaceChildren();pager.replaceChildren();
  for(const b of filter.children)b.setAttribute('aria-pressed',String(b.dataset.pick===pick));
  for(const row of rows.slice(page*pageSize,page*pageSize+pageSize)){
   const node=el('div','','story2');
   const tagCls=row.label==='正面'?'tag ok':row.label==='负面'?'tag warn':'tag';
   const tag=el('span',row.label+' '+fmt(row.confidence,'%',0),tagCls);
   const body=el('div','','story2-body');
   const metaParts=[row['发布时间'],row['媒体'],typeof row.direct==='boolean'?(row.direct?'直接相关':'行业/关联'):''].filter(Boolean);
   if(metaParts.length)body.append(el('span',metaParts.join(' · '),'story2-meta'));
   body.append(/^https?:\/\//i.test(row.原文)?link(row.新闻标题,row.原文):el('span',row.新闻标题));
   if(row.zh)body.append(el('span','机译参考：'+row.zh,'story2-zh'));
   node.append(tag,body);list.append(node);
  }
  if(!rows.length)list.append(el('div','当前筛选条件下没有新闻标题。','empty-note'));
  if(rows.length>pageSize){
   const prev=el('button','上一页'),next=el('button','下一页');
   prev.type='button';next.type='button';
   prev.disabled=!page;next.disabled=(page+1)*pageSize>=rows.length;
   prev.onclick=()=>{page--;draw()};next.onclick=()=>{page++;draw()};
   pager.append(prev,el('span',(page+1)+' / '+Math.ceil(rows.length/pageSize)+' 页（共 '+rows.length+' 条）'),next);
  }
 }
 const filterOpts=[['全部',d.rows.length],...(hasDirect?[['直接相关',directCnt]]:[]),...names.map(k=>[k,d.counts[k]||0])];
 for(const [name,cnt] of filterOpts){
  const b=el('button',name+' ('+cnt+')');b.type='button';b.dataset.pick=name;
  b.onclick=()=>{pick=name;page=0;draw()};filter.append(b);
 }
 box.append(filter,list,pager);draw();
}

function renderMacroSection(sec,d,err){
 if(err||!d){
  sec.append(el('div',err||'美国宏观指标暂不可用。','empty-note'));
  return;
 }
 const metaHints={
  FEDFUNDS:{tip:'美联储核心基准利率，直接影响无风险收益率与成长股折现率。',meaning:'货币政策松紧锚；影响融资成本与估值折现率',lag:'月均值，次月初更新'},
  UNRATE:{tip:'美国季调失业率，反映劳动力市场供需松紧。',meaning:'就业景气度；快速上行常预示衰退风险',lag:'月度，次月首个周五发布'},
  CPIAUCSL:{tip:'消费者价格指数同比涨幅，美联储长期通胀参考目标约为 2%。',meaning:'通胀压力指标；高于 2% 目标压制降息空间',lag:'月度，次月中旬发布'},
  GDP:{tip:'美国名义国内生产总值（季调折年率，单位万亿美元）。',meaning:'宏观总需求名义规模',lag:'季度，季末后约 1 个月出初值'}
 };
 const kpiItems=[],detailRows=[];
 d.series.forEach((r,i)=>{
  const vals=r.values,last=vals.at(-1),prev=vals.at(-2);
  const diff=last-prev;
  const stepBack=r.key==='GDP'?4:12;
  const yoyPrev=vals.length>stepBack?vals[vals.length-1-stepBack]:null;
  const yoyDiff=yoyPrev!==null?(r.key==='GDP'?(last/yoyPrev-1)*100:(last-yoyPrev)):null;
  const isUsd=r.unit==='万亿美元';
  const hint=metaHints[r.key]||{tip:'',meaning:'',lag:''};
  const deltaStr=(diff>0?'+':'')+fmt(diff,isUsd?' 万亿':' pct',2);
  let deltaTone='neutral';
  if(r.key==='CPIAUCSL'||r.key==='UNRATE')deltaTone=diff>0.05?'warn':diff<-0.05?'up':'neutral';
  else if(r.key==='GDP')deltaTone=diff>0?'up':'down';
  kpiItems.push({
   label:r.title,
   value:isUsd?'$'+fmt(last,' 万亿'):fmt(last,r.unit),
   delta:'较上期 '+deltaStr,
   deltaTone,
   sub:r.dates.at(-1)+(yoyDiff!==null?' · 较上年 '+(r.key==='GDP'?signedPct(yoyDiff,1):signed(yoyDiff,' pct',2)):''),
   tip:hint.tip
  });
  detailRows.push([
   r.title,isUsd?'$'+fmt(last,' 万亿'):fmt(last,r.unit),r.dates.at(-1),deltaStr,
   yoyDiff!==null?(r.key==='GDP'?signedPct(yoyDiff,1):signed(yoyDiff,' pct',2)):'—',
   {text:hint.meaning+'（'+hint.lag+'）',cls:'muted-cell'}
  ]);
 });
 kpiGrid(sec,kpiItems);
 // Build one unified 36-month calendar X-axis across all 4 macro charts
 const allDates=d.series.flatMap(r=>r.dates).filter(x=>/^\d{4}-\d{2}$/.test(x)).sort();
 const endYM=allDates.at(-1)||'';
 const commonAxis=[];
 if(endYM){
  const [ey,em]=endYM.split('-').map(Number);
  for(let k=35;k>=0;k--){
   const total=ey*12+(em-1)-k;
   const y=Math.floor(total/12),m=(total%12)+1;
   commonAxis.push(y+'-'+String(m).padStart(2,'0'));
  }
 }
 const plots=el('div','','plots-grid even');
 sec.append(plots);
 d.series.forEach((r,i)=>{
  const byDate=Object.fromEntries(r.dates.map((dt,idx)=>[dt,r.values[idx]]));
  const alignedLabels=commonAxis.length?commonAxis:r.dates;
  const alignedVals=commonAxis.length?commonAxis.map(dt=>dt in byDate?byDate[dt]:null):r.values;
  const isQuarterly=r.key==='GDP';
  graph(plots,r.title,alignedLabels,[[r.title,alignedVals]],{
   unit:r.unit==='%'?'%':'',
   color:[colors[i]],
   short:true,
   connectNulls:true,
   showSymbol:isQuarterly,
   sub:'单位：'+r.unit+(isQuarterly?'（季度公布）':'')+' · 截至 '+r.dates.at(-1),
   refLine:r.key==='CPIAUCSL'?{y:2.0,label:'2.0% 通胀目标',color:'#c97b23'}:null
  });
 });
 table(sec,'宏观观测速览与投研含义',['指标','最新值','观测期','较上期变化','较一年前','投研含义与发布滞后'],detailRows,{sub:'四张图已统一对齐至同一近 3 年月度时间轴（季度 GDP 仅标真实公布期，未公布月份留空不外推）'});
}

// =========================================================================
// 5 Page Controllers
// =========================================================================

async function postJson(path,body,token,timeoutMs=45000){
 const ctrl=new AbortController();
 const timer=setTimeout(()=>ctrl.abort(),timeoutMs);
 try{
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Panel':token},body:JSON.stringify(body),signal:ctrl.signal});
  return await r.json();
 }finally{
  clearTimeout(timer);
 }
}

function collectDataSource(sources,warnings,res,label){
 if(!res||res.error)return;
 sources.push({name:res.source,label,at:res.at,url:res.endpoint,stale:Boolean(res.stale),note:res.license||res.note||''});
 if(res.stale)warnings.push(label+' 使用过期缓存');
 if(res.warning)warnings.push(res.warning);
}

function collectAnalysisSource(sources,warnings,res){
 if(!res||res.error)return;
 if(Array.isArray(res.sources))sources.push(...res.sources);
 if(Array.isArray(res.warnings))warnings.push(...res.warnings);
}

const pageHandlers={
 // PAGE 1: 01 个股研究 (财报/行情/预期/估值/同业/SEC申报 一站式)
 async research(token,force=false){
  const f=force?{force:true}:{};
  const reqs=[
   postJson('/data',{symbol,field:'prices',...f},token).catch(()=>({error:'日线行情拉取失败'})),
   postJson('/data',{symbol,field:'financials',...f},token).catch(()=>({error:'财报摘要拉取失败'})),
   postJson('/data',{symbol,field:'forecasts',...f},token).catch(()=>({error:'盈利预期拉取失败'})),
   postJson('/analysis',{module:'valuation',symbol,growth:options.growth,discount:options.discount,terminal:options.terminal,...f},token).catch(()=>({error:'估值模块暂不可用'})),
   postJson('/analysis',{module:'peers',symbol,...f},token).catch(()=>({error:'同业对比暂不可用'})),
   enabledKeys.SEC_USER_AGENT
    ?postJson('/data',{symbol,field:'filings',...f},token).catch(()=>({error:'SEC 申报拉取失败'}))
    :Promise.resolve({needsSec:true})
  ];
  const [prices,financials,forecasts,valRes,peersRes,filings]=await Promise.all(reqs);
  const sources=[],warnings=[];
  collectDataSource(sources,warnings,prices,symbol+' 日线行情');
  collectDataSource(sources,warnings,financials,symbol+' 财报摘要');
  collectDataSource(sources,warnings,forecasts,symbol+' 盈利预期');
  if(!filings.needsSec)collectDataSource(sources,warnings,filings,symbol+' SEC 10-K/10-Q/8-K');
  collectAnalysisSource(sources,warnings,valRes);
  collectAnalysisSource(sources,warnings,peersRes);
  return {
   computed:valRes.computed||peersRes.computed||new Date().toISOString(),
   sources,
   warnings:[...new Set(warnings)],
   data:{prices,financials,forecasts,filings,valuation:valRes,peers:peersRes}
  };
 },

 // PAGE 2: 02 机构与高管 (13F 机构持仓 + 伯克希尔 13F 季度变动 + 近 90 天 Form 4 高管交易)
 async institutional(token,force=false){
  const f=force?{force:true}:{};
  const fetchInsiders=async()=>{
   if(enabledKeys.SEC_USER_AGENT){
    try{
     const secRes=await postJson('/data',{symbol,field:'form4',...f},token);
     if(secRes&&!secRes.error)return secRes;
    }catch{}
   }
   return postJson('/data',{symbol,field:'insiders',...f},token).catch(()=>({error:'Form 4 高管交易拉取失败'}));
  };
  const [holders,insiders,berkshireDiff]=await Promise.all([
   postJson('/data',{symbol,field:'holders',...f},token).catch(()=>({error:'13F 机构持仓拉取失败'})),
   fetchInsiders(),
   enabledKeys.SEC_USER_AGENT
    ?postJson('/data',{symbol,field:'berkshire_diff',...f},token).catch(()=>({error:'伯克希尔 13F 季度变动拉取失败'}))
    :Promise.resolve({needsSec:true})
  ]);
  const sources=[],warnings=[];
  collectDataSource(sources,warnings,holders,symbol+' 13F 机构持仓');
  collectDataSource(sources,warnings,insiders,symbol+(insiders?.coverage==='sec_official'?' SEC 官方 Form 4':' Form 4 摘录'));
  if(!berkshireDiff.needsSec)collectDataSource(sources,warnings,berkshireDiff,'伯克希尔 13F 季度变动');
  return {
   computed:new Date().toISOString(),
   sources,
   warnings:[...new Set(warnings)],
   data:{holders,insiders,berkshireDiff}
  };
 },

 // PAGE 3: 03 情绪与宏观 (FinBERT 舆情 + FRED 宏观)
 async 'sentiment-macro'(token,force=false){
  const f=force?{force:true}:{};
  const [sentRes,macroRes]=await Promise.all([
   postJson('/analysis',{module:'sentiment',symbol,...f},token,90000).catch(()=>({error:'新闻情绪加载超时（首次运行正在后台下载 FinBERT 权重，可稍后点刷新）'})),
   postJson('/analysis',{module:'macro',symbol,...f},token,45000).catch(()=>({error:'宏观数据加载超时，请点击刷新重试'}))
  ]);
  const sources=[],warnings=[];
  collectAnalysisSource(sources,warnings,sentRes);
  collectAnalysisSource(sources,warnings,macroRes);
  return {
   computed:sentRes.computed||macroRes.computed||new Date().toISOString(),
   sources,
   warnings:[...new Set(warnings)],
   data:{sentiment:sentRes,macro:macroRes}
  };
 },

 // PAGE 4: 04 策略回测
 async backtest(token,force=false){
  return postJson('/analysis',{module:'backtest',symbol,window:options.window,fee_bps:options.fee_bps,...(force?{force:true}:{})},token);
 },

 // PAGE 5: 05 组合风险
 async portfolio(token,force=false){
  return postJson('/analysis',{module:'portfolio',symbol,symbols:options.symbols,method:options.method,...(force?{force:true}:{})},token);
 }
};

const pageRenderers={
 research(bundle){
  const {prices,financials,forecasts,filings,valuation,peers}=bundle;
  setSubnav([['sec-market','行情与财报'],['sec-valuation','企业估值 (DCF)'],['sec-peers','同业对比'],['sec-ai','AI 解读']]);

  // Extract price stats
  const pRows=(!prices.error&&Array.isArray(prices.rows))?[...prices.rows].reverse():[];
  const dates=pRows.map(r=>r['日期']);
  const closes=pRows.map(r=>parseNum(r['复权收盘'])??parseNum(r['收盘']));
  const lastClose=closes.at(-1),firstClose=closes[0];
  const periodRet=(Number.isFinite(lastClose)&&Number.isFinite(firstClose)&&firstClose>0)?((lastClose/firstClose-1)*100):null;
  const maxP=closes.length?Math.max(...closes.filter(Number.isFinite)):null;
  const minP=closes.length?Math.min(...closes.filter(Number.isFinite)):null;

  const valData=!valuation.error?valuation.data:null;
  const hasDcf=Boolean(valData&&valData.dcfAvailable!==false&&Number.isFinite(valData.value)&&Number.isFinite(valData.close));
  const peersData=!peers.error?peers.data:null;
  const valGap=hasDcf?((valData.value/valData.close-1)*100):null;
  const peerSelf=peersData?peersData.rows[0]:null;
  const peRel=(peerSelf&&Number.isFinite(peerSelf.pe)&&Number.isFinite(peersData.median.pe)&&peersData.median.pe>0)?((peerSelf.pe/peersData.median.pe-1)*100):null;

  $('#period').textContent=(dates.length?dates[0]+' 至 '+dates.at(-1)+'（'+dates.length+' 个交易日）':'个股综合研究')+'　·　一站式整合行情走势、财报预期、简化 DCF 与同业横评';

  // Composite Takeaway
  const parts=[];
  if(Number.isFinite(lastClose))parts.push('最近收盘 '+money(lastClose)+(periodRet!==null?'（近区间 '+signedPct(periodRet,1)+'）':''));
  if(valGap!==null)parts.push('DCF 情景估值 '+money(valData.value)+'（'+signedPct(valGap,1)+'）');
  else if(valData&&valData.dcfAvailable===false)parts.push('FCF/股 '+money(valData.fcf)+'（不适用 DCF）');
  if(peRel!==null){
   const peerCnt=(peersData?.rows?.length||1)-1;
   const peerRef=peerCnt===1?('可比股 '+peersData.rows[1].symbol):'同业中位数';
   parts.push('市盈率较'+peerRef+(peRel<0?'折价 ':'溢价 ')+fmt(Math.abs(peRel),'%',1));
  }

  const delisted=Boolean(prices.delisted_or_halted);
  const lagDays=Number(prices.price_lag_days||0);
  const idChanged=Boolean(prices.identity_changed&&prices.resolved_symbol);
  renderTakeaway({
   tone:delisted||idChanged||(hasDcf&&(valData.residual/valData.value*100)>=70)?'warn':(periodRet>0?'up':''),
   pill:idChanged?'标的身份变更警示':delisted?'疑似退市 / 行情停更':'个股一站式速览',
   headline:(idChanged?'⚠ '+symbol+' 已被数据源重定向至 '+prices.resolved_symbol+'（请核实身份） · ':'')+(delisted?'⚠ 行情停留在 '+dates.at(-1)+'（已停更 '+lagDays+' 天，非现价） · ':'')+(parts.join(' · ')||symbol+' 综合研究面板'),
   body:(idChanged?'重要警示：输入代码 '+symbol+' 已被数据源重定向至 '+prices.resolved_symbol+'（可能已更名、合并或代码复用），下方行情对应 '+prices.resolved_symbol+'，请先核实标的身份！ ':'')+(delisted?'重要警示：该标的最新收盘记录停留在 '+dates.at(-1)+'，距今已停更 '+lagDays+' 天，极可能已退市、并购退市或长期停牌，页面价格仅为历史最后交易日记录，切勿当作当前市价！ ':'')+'本页将行情、财报与分析师预期、自由现金流折现（DCF）与同业对比整合在同一视图。DCF 默认假设（8%/10%/2.5%）属保守基准（约 16× FCF），对高成长龙头常低于现价，请结合敏感性矩阵自行调整增速与折现率。',
   tags:[
    ...(idChanged?[{text:'代码已重定向至 '+prices.resolved_symbol,kind:'caution'}]:[]),
    ...(delisted?[{text:'行情停更 '+lagDays+' 天（非现价）',kind:'caution'}]:[]),
    ...(periodRet!==null?[{text:'近 '+dates.length+' 日涨跌 '+signedPct(periodRet,1),kind:periodRet>0?'good':periodRet<0?'bad':''}]:[]),
    ...(valGap!==null?[{text:'DCF 隐含空间 '+signedPct(valGap,1),kind:valGap>0?'good':valGap<0?'bad':''}]:[]),
    ...(valData&&valData.dcfAvailable===false?[{text:'FCF 为负 · 不适用 DCF',kind:'caution'}]:[]),
    ...(hasDcf&&valData.residual/valData.value>=0.7?[{text:'DCF 终值占比 '+pct(valData.residual/valData.value*100,1),kind:'caution'}]:[]),
    ...(peRel!==null?[{text:'PE 相对同业 '+signedPct(peRel,1),kind:peRel<0?'good':'caution'}]:[])
   ]
  });

  // Section 1: 行情 + 财报 + 分析师预期
  const s1=createSection('sec-market','PART 01','行情走势 · 财报与盈利预期','日线价格轨迹、历史年度业绩与一致预期');
  const latestFin=(!financials.error&&financials.rows?.length)?financials.rows[0]:null;
  const finCols=latestFin?Object.keys(latestFin):[];
  const revKey=finCols.find(k=>k.startsWith('营收'));
  const niKey=finCols.find(k=>k.startsWith('净利'));
  const epsKey=finCols.find(k=>k.startsWith('EPS'));
  const finCur=financials.currency||'USD';
  const finUnit=financials.unit||'百万';
  const finUnitLbl=finCur==='USD'?(finUnit+'美元'):(finUnit+' '+finCur);
  const latestFc=(!forecasts.error&&forecasts.rows?.length)?forecasts.rows[0]:null;
  kpiGrid(s1.sec,[
   {label:'最新收盘价',value:money(lastClose),valTone:tone(periodRet),delta:periodRet!==null?'区间 '+signedPct(periodRet,1):'—',deltaTone:tone(periodRet)||'neutral',sub:dates.at(-1)?'交易日 '+dates.at(-1):'行情暂缺',tip:'最新复权/收盘价及当前窗口内的累计涨跌幅。'},
   {label:'区间极值范围',value:Number.isFinite(minP)&&Number.isFinite(maxP)?money(minP)+' – '+money(maxP):'—',delta:dates.length?dates.length+' 交易日':'—',deltaTone:'neutral',sub:'观察窗口内收盘最低至最高',tip:'展示当前行情窗口内的收盘价格波动区间。'},
   {label:'最新财报营收',value:latestFin&&revKey&&latestFin[revKey]?String(latestFin[revKey])+(finUnit==='百万'?' M':''):'—',delta:latestFin?String(latestFin['财年']):'暂缺',deltaTone:finCur!=='USD'?'warn':'neutral',sub:latestFin&&niKey&&latestFin[niKey]?'净利 '+latestFin[niKey]+' · EPS '+(epsKey?latestFin[epsKey]:'—')+'（'+finUnitLbl+'）':'单位：'+finUnitLbl,tip:'来自公开财报摘要表的最新报告期/TTM 营业收入与净利润；海外 ADR 按原披露币种列示，不自动换汇。'},
   {label:'分析师预期 EPS',value:latestFc&&latestFc['平均 EPS']?String(latestFc['平均 EPS']):'—',delta:latestFc?String(latestFc['预测财年']):'暂缺',deltaTone:'warn',sub:latestFc&&latestFc['平均营收']?'预期营收 '+latestFc['平均营收']:'分析师一致预期，非实际业绩',tip:'市场卖方分析师一致预期均值，存在随财报季频繁上调或下修的现实风险。'}
  ]);

  if(dates.length){
   const pGrid=el('div','','plots-grid single');s1.sec.append(pGrid);
   graph(pGrid,symbol+' 日线收盘走势（美元）',dates,[['复权收盘价',closes]],{sub:'共 '+dates.length+' 个交易日，最新 '+dates.at(-1)});
  }

  const dGrid=el('div','','detail-grid');s1.sec.append(dGrid);
  if(!financials.error&&financials.rows?.length){
   const fCols=Object.keys(financials.rows[0]);
   table(dGrid,'历史财报摘要（'+finUnitLbl+'）',fCols,financials.rows.map(r=>fCols.map(k=>r[k]??'—')),{sub:finCur!=='USD'?'披露币种为 '+finCur+'，美股股价为 USD，跨币种对比请注意汇率换算':'公开财报口径，缺失显示 —'});
  }else{
   panel('历史财报摘要','',dGrid).append(el('div',financials.error||'暂无财报摘要数据。','empty-note'));
  }
  if(!forecasts.error&&forecasts.rows?.length){
   const fcCols=Object.keys(forecasts.rows[0]);
   const fcCur=forecasts.currency||'USD';
   const fcAna=forecasts.analysts?('覆盖 '+forecasts.analysts+' 位分析师 · '):'';
   const fcUpd=forecasts.updated_date?('抓取日 '+forecasts.updated_date+' · '):'';
   table(dGrid,'分析师一致盈利预期（'+fcCur+'）',fcCols,forecasts.rows.map(r=>fcCols.map(k=>r[k]??'—')),{sub:fcAna+fcUpd+'B=十亿，M=百万；仅为市场预期，非业绩承诺'});
  }else{
   panel('分析师一致盈利预期','',dGrid).append(el('div',forecasts.error||'暂无分析师预期数据。','empty-note'));
  }

  // SEC 10-K/10-Q/8-K/20-F/6-K filings table
  if(filings&&!filings.needsSec&&!filings.error&&filings.rows?.length){
   const formLabel=f=>f==='10-K'?'年报':f==='10-Q'?'季报':f==='20-F'?'年报 (ADR)':f==='6-K'?'季报/公告 (ADR)':'重大事项';
   const secRows=filings.rows.map(r=>[
    r['披露日期']||'—',
    {text:r['表单']||'—',badge:formLabel(r['表单']),badgeCls:(r['表单']==='10-K'||r['表单']==='20-F')?'buy':''},
    r['报告期']||'—',
    /^https:\/\//i.test(r['原文']||'')?link('SEC 原文',r['原文']):'—'
   ]);
   table(s1.sec,'SEC 近期财报与重大事项申报（10-K / 10-Q / 8-K / 20-F / 6-K）',['披露日期','表单','报告期','官方原文'],secRows,{sub:'直连 SEC EDGAR 官方归档（含中概/海外 ADR 的 20-F / 6-K）',initialLimit:6});
  }else if(filings?.needsSec){
   const fp=panel('SEC 近期财报与重大事项申报（10-K / 10-Q / 8-K）','免费免 Key，只需填联系邮箱即可直连 SEC EDGAR',s1.sec);
   const note=el('div','','empty-note');
   note.append('在顶栏「密钥配置」填写 SEC 联系信息（英文名 + 空格 + 邮箱）后，即可在此查看该股最近 25 份官方 10-K / 10-Q / 8-K 原文。 ');
   const cfgBtn=el('button','去填写 SEC 联系信息','ghost-btn');
   cfgBtn.type='button';cfgBtn.onclick=()=>$('#keyBtn').click();
   note.append(cfgBtn);fp.append(note);
  }else if(filings?.error){
   panel('SEC 近期财报与重大事项申报（10-K / 10-Q / 8-K）','',s1.sec).append(el('div',filings.error,'empty-note'));
  }

  // Section 2: 企业估值
  const s2=createSection('sec-valuation','PART 02','企业估值（简化 DCF 情景模拟）','自由现金流折现与 5×5 敏感性矩阵');
  renderValuationSection(s2.sec,s2.head,valData,valuation.error);

  // Section 3: 同业对比
  const s3=createSection('sec-peers','PART 03','同业横评','相对估值倍数与盈利质量对照');
  renderPeersSection(s3.sec,peersData,peers.error);

  // Section 4: 可选云端 AI 解读（D4：OpenAI 兼容接口，仅基于当前页已核验结构化数据）
  const s4=createSection('sec-ai','PART 04','AI 解读摘要（云端 OpenAI 兼容接口）','仅把当前页已核验的结构化数据与来源送入模型，禁止编造新数字');
  const aiBtn=el('button','生成 AI 解读（'+aiConfig.model+'）','main');
  aiBtn.type='button';
  s4.head.append(aiBtn);
  const aiOut=el('div','点击右上角按钮调用你在「密钥配置」中填写的云端 OpenAI 兼容接口，对本页行情、估值与同业数据生成中文摘要；未配置 API Key 时保持静默，不影响常规研究。','empty-note');
  s4.sec.append(aiOut);
  aiBtn.onclick=async()=>{
   aiBtn.disabled=true;
   aiOut.className='empty-note';
   aiOut.textContent='正在调用云端 OpenAI 兼容接口（'+aiConfig.model+'）生成摘要…';
   const lines=[
    '标的：'+symbol,
    '行情：最近收盘 '+money(lastClose)+'（近 '+dates.length+' 日 '+signedPct(periodRet,1)+'，区间 '+money(minP)+' - '+money(maxP)+'）'
   ];
   if(hasDcf)lines.push('简化DCF：估值 '+money(valData.value)+'/股，较现价 '+signedPct(valGap,1)+'，终值占比 '+pct(valData.residual/valData.value*100,1)+'，PE '+fmt(valData.pe,'×')+'，EPS '+money(valData.eps)+'，FCF/股 '+money(valData.fcf));
   else if(valData)lines.push('估值指标：PE '+fmt(valData.pe,'×')+'，预期 PE '+fmt(valData.forward,'×')+'，EPS '+money(valData.eps)+'，FCF/股 '+money(valData.fcf)+'（FCF 非正，不适用永续 DCF）');
   if(peersData)lines.push('同业对比：'+peersData.rows.map(r=>r.symbol+'(PE='+fmt(r.pe,'×')+', 净利率='+pct(r.margin)+', ROE='+pct(r.roe)+')').join('；')+'；同业中位数 PE='+fmt(peersData.median.pe,'×')+'、净利率='+pct(peersData.median.margin));
   const srcLabels=[...document.querySelectorAll('#refs a')].map(a=>a.textContent);
   if(srcLabels.length)lines.push('数据来源标注：'+srcLabels.join(' | '));
   try{
    if(!panelToken){
     const st=await (await fetch('/status')).json();
     panelToken=st.token;
    }
    const res=await postJson('/analysis/ai',{context:lines.join('\n')},panelToken);
    if(res.error){aiOut.textContent=res.error;return}
    if(res.status==='ok'&&res.text){
     const u=res.usage;
     const usageTxt=u&&u.total_tokens?(' · 消耗 '+u.total_tokens.toLocaleString('zh-CN')+' tokens（输入 '+(u.prompt_tokens||0).toLocaleString('zh-CN')+' / 输出 '+(u.completion_tokens||0).toLocaleString('zh-CN')+'）'):'';
     aiOut.className='panel ai-result';
     aiOut.replaceChildren(
      el('div','AI 生成，仅供参考 · 模型 '+res.model+usageTxt+'（云端 OpenAI 兼容接口，仅基于上方已核验数据）','ai-badge'),
      el('pre',res.text,'ai-text')
     );
    }else{
     aiOut.textContent=res.reason||'未启用 AI 解读，请在顶栏「密钥配置」填入 AI API Key 与 Base URL。';
    }
   }catch{
    aiOut.textContent='调用失败，请检查网络连接或确认已配置正确的 OpenAI 兼容 Base URL 与 API Key。';
   }finally{
    aiBtn.disabled=false;
   }
  };

  return [
   ['行情与财报口径','日线优先取 Yahoo Finance 复权收盘，失败时自动降级至 Stock Analysis；年度财报与分析师一致预期取自 Stock Analysis 公开汇总页。'],
   ['估值与同业算法','DCF 按每股自由现金流 5 年复利 + 戈登永续终值折现；同业按 Finviz 名单取前 3 家可比公司，中位数不含当前标的且不将缺失值按 0 计算。'],
   ['现实研究提醒','DCF 未拆分净现金/债务与股权稀释且对终值敏感；分析师预期随宏观与财报动态修正；不同同业财年截止日与会计细节存在差异。']
  ];
 },

 institutional(bundle){
  const {holders,insiders,berkshireDiff}=bundle;
  setSubnav([['sec-13f','13F 机构持仓'],['sec-berkshire','伯克希尔 13F 季度变动'],['sec-form4','近 90 天 Form 4']]);

  const hasHolders=!holders.error&&Array.isArray(holders.rows);
  const hasInsiders=!insiders.error&&Array.isArray(insiders.rows);
  const hRows=hasHolders?holders.rows:[];
  const iRows=hasInsiders?insiders.rows:[];

  const quarterEnd=hRows[0]?.['报告期末']||'—';
  const isSecForm4=hasInsiders&&insiders.coverage==='sec_official';
  const windowRange=(insiders.window_start&&insiders.window_end)?(insiders.window_start+' 至 '+insiders.window_end):'近 90 天';
  const coverageLabel=isSecForm4?'SEC 官方 Form 4':'Finviz 近 90 日摘录（非全量）';
  const buys=hasInsiders?iRows.filter(r=>/buy|purchase/i.test(String(r['交易']||''))||String(r['代码']||'').toUpperCase()==='P'):[];
  const sells=hasInsiders?iRows.filter(r=>/sale|sell/i.test(String(r['交易']||''))||String(r['代码']||'').toUpperCase()==='S'):[];
  const others=hasInsiders?(iRows.length-buys.length-sells.length):0;

  $('#period').textContent='13F 机构季度持仓（截止 '+quarterEnd+'，滞后约 45 天）　·　Form 4 内部人交易（'+windowRange+' · '+(hasInsiders?coverageLabel:'数据缺失')+'）';

  if(!hasInsiders&&!hasHolders){
   renderTakeaway({
    tone:'warn',
    pill:'数据降级 / 暂缺',
    headline:symbol+' 机构持仓与高管交易数据均未成功获取，暂不输出方向性结论',
    body:'13F 机构持仓：'+(holders.error||'未返回数据')+'；Form 4 高管交易：'+(insiders.error||'未返回数据')+'。系统不会将缺失数据按 0 笔处理，请检查网络或配置 SEC 联系信息后点击「强制刷新」。',
    tags:[
     {text:'13F 获取失败',kind:'caution'},
     {text:'Form 4 获取失败',kind:'caution'}
    ]
   });
  }else if(!hasInsiders){
   renderTakeaway({
    tone:'warn',
    pill:'部分数据缺失',
    headline:symbol+' Form 4 高管交易获取失败，暂仅展示 13F 机构持仓（截止 '+quarterEnd+'）',
    body:'高管交易接口返回异常（'+(insiders.error||'数据缺失')+'），系统已停止生成内部人买卖方向结论，避免误将缺失当作零笔交易。13F 持仓存在约 45 天滞后且不含空头/期权对冲。',
    tags:[
     {text:'13F 截止日 '+quarterEnd+'（滞后约 45 天）',kind:'caution'},
     {text:'Form 4 数据缺失',kind:'caution'}
    ]
   });
  }else if(iRows.length===0){
   renderTakeaway({
    tone:'',
    pill:'筹码与内部人监控',
    headline:symbol+' 近 90 天（'+windowRange+'）未检索到已成交 Form 4 买卖记录；13F 持仓截止 '+quarterEnd,
    body:'本次已按交易日期严格限定在 '+windowRange+'（'+coverageLabel+'），该窗口内无已成交非衍生品买卖申报。'+(isSecForm4?'':'Finviz 仅展示公开摘录，配置 SEC 联系信息可直连 SEC 官方全量 Form 4。')+'13F 仅覆盖报告期末多头美股持仓，存在约 45 天滞后。',
    tags:[
     {text:'13F 截止日 '+quarterEnd+'（滞后约 45 天）',kind:'caution'},
     {text:'窗口 '+windowRange,kind:''},
     {text:coverageLabel,kind:isSecForm4?'good':'caution'}
    ]
   });
  }else{
   const netBias=sells.length>buys.length*2&&sells.length>=3?'近 90 天内部人以常规减持/兑现为主':buys.length>sells.length&&buys.length>=1?'近 90 天出现内部人主动增持信号':'近 90 天买卖记录较为均衡或有限';
   renderTakeaway({
    tone:sells.length>0&&buys.length===0?'warn':buys.length>0?'up':'',
    pill:'筹码与内部人监控',
    headline:symbol+' '+netBias+'（'+windowRange+'：卖出 '+sells.length+' 笔 / 买入 '+buys.length+' 笔）；13F 持仓截止 '+quarterEnd,
    body:'现实解读注意：上述统计严格限定于 '+windowRange+'（'+coverageLabel+'）。美股高管大量卖出常属于提前数月设定的 10b5-1 自动化减持计划或股权激励缴税，单一减持不必然看空；而高管自掏腰包在公开市场买入（Buy/P）往往具备更强信号价值。13F 存在约 45 天滞后且不含空头/期权对冲。',
    tags:[
     {text:'13F 截止日 '+quarterEnd+'（滞后约 45 天）',kind:'caution'},
     {text:'近 90 天卖出 '+sells.length+' 笔',kind:sells.length?'caution':''},
     {text:'近 90 天买入 '+buys.length+' 笔',kind:buys.length?'good':''},
     {text:coverageLabel,kind:isSecForm4?'good':'caution'}
    ]
   });
  }

  // Section 1: 13F
  const s1=createSection('sec-13f','PART 01','13F 机构持仓','季末机构多头持仓分布 · 披露滞后约 45 天');
  if(hRows.length){
   const valsM=hRows.map(r=>parseNum(r['市值（千美元）'])).filter(Number.isFinite);
   const top1ValB=valsM.length?valsM[0]/1e6:null;
   const top10ValB=valsM.slice(0,10).reduce((a,b)=>a+b,0)/1e6;
   kpiGrid(s1.sec,[
    {label:'13F 报告期末',value:quarterEnd,delta:'披露滞后约 45 天',deltaTone:'warn',sub:'非当前实时持仓',tip:'SEC 规定管理规模超 1 亿美元的机构在季末后 45 日内披露 13F，数据天然滞后。'},
    {label:'已载入机构数',value:hRows.length+' 家',delta:'按来源前 50 展示',deltaTone:'neutral',sub:'不含期权与空头头寸',tip:'仅统计公开多头普通股持仓，不包含做空、互换或期权对冲仓位。'},
    {label:'首位机构市值',value:top1ValB!==null?'$'+fmt(top1ValB,' B'):'—',delta:hRows[0]['机构']?String(hRows[0]['机构']).slice(0,18):'—',deltaTone:'neutral',sub:'单位：十亿美元（按季末价）',tip:'展示列表中排名第一的机构在报告期末的持仓市值。'},
    {label:'前 10 机构合计',value:top10ValB?'$'+fmt(top10ValB,' B'):'—',delta:'头部机构集中度',deltaTone:'neutral',sub:'1 B = 10 亿美元',tip:'前 10 大展示机构持仓市值加总，反映头部被动/主动资金规模。'}
   ]);

   const top10=hRows.slice(0,10);
   const pGrid=el('div','','plots-grid single');s1.sec.append(pGrid);
   bars(pGrid,'前 10 展示机构期末持仓市值（十亿美元）',top10.map(r=>String(r['机构']||'').slice(0,28)),[['期末市值 ($B)',top10.map(r=>{const v=parseNum(r['市值（千美元）']);return v!==null?Number((v/1e6).toFixed(2)):0})]],{unit:' B',horizontal:true,sub:'数据截止 '+quarterEnd+' · 不含期权'});

   const rows=hRows.map((r,idx)=>{
    const sh=parseNum(r['股数']),mv=parseNum(r['市值（千美元）']);
    return [
     String(idx+1),
     r['机构']||'—',
     r['报告期末']||'—',
     sh!==null?sh.toLocaleString('zh-CN'):(r['股数']??'—'),
     mv!==null?'$'+fmt(mv/1e6,' B',2):'—'
    ];
   });
   table(s1.sec,'13F 机构持仓明细',['#','机构名称','报告期末','持股数量','季末市值（十亿美元）'],rows,{sub:'按来源顺序展示前 50 条，点击可展开全部',initialLimit:10});
  }else{
   s1.sec.append(el('div',(holders.error||'暂无 13F 机构持仓数据。')+'（提示：如需查询伯克希尔完整 13F 或其他 SEC 原始申报，可在顶部「数据中心与密钥」配置 SEC 联系信息。）','empty-note'));
  }

  // Section 2: 伯克希尔最新 13F 跨季持仓变动（SEC EDGAR 原始 XML 解析）
  const sB=createSection('sec-berkshire','PART 02','伯克希尔（Berkshire）最新 13F 季度持仓变动','SEC EDGAR 原始 13F-HR XML 跨季对比（全组合，与当前个股无关，滞后约 45 天）');
  if(berkshireDiff&&!berkshireDiff.needsSec&&!berkshireDiff.error&&Array.isArray(berkshireDiff.rows)&&berkshireDiff.rows.length){
   const bRows=berkshireDiff.rows;
   const currQ=bRows[0]['本期截止']||'—',prevQ=bRows[0]['上期截止']||'—';
   const cntNew=bRows.filter(r=>r['变动类型']==='新进').length;
   const cntAdd=bRows.filter(r=>r['变动类型']==='增持').length;
   const cntCut=bRows.filter(r=>r['变动类型']==='减持').length;
   const cntExit=bRows.filter(r=>r['变动类型']==='清仓').length;
   const cntMiss=bRows.filter(r=>r['变动类型']==='数据缺失').length;
   kpiGrid(sB.sec,[
    {label:'对比报告期',value:currQ,delta:'上期 '+prevQ,deltaTone:'warn',sub:'披露滞后约 45 天，不含期权',tip:'对比伯克希尔最近两份 SEC 13F-HR 申报，按 CUSIP 聚合普通股持仓。'},
    {label:'新进 / 增持',value:cntNew+' / '+cntAdd,valTone:(cntNew+cntAdd)>0?'up':'',delta:'新进 '+cntNew+' · 增持 '+cntAdd,deltaTone:'up',sub:'加仓或建仓标的数量',tip:'相对上一季度新增建仓或持股数增加的公司数量。'},
    {label:'减持 / 清仓',value:cntCut+' / '+cntExit,valTone:(cntCut+cntExit)>0?'down':'',delta:'减持 '+cntCut+' · 清仓 '+cntExit,deltaTone:'warn',sub:cntMiss?'另有 '+cntMiss+' 项字段缺失未归类清仓':'减仓或退出标的数量',tip:'相对上一季度持股数减少或完全清仓的公司数量；字段缺失项单独标注，绝不误判清仓。'},
    {label:'覆盖持仓总数',value:bRows.length+' 只',delta:'不含期权头寸',deltaTone:'neutral',sub:'按市值变动绝对值排序',tip:'两期合并去重后的普通股 CUSIP 总数。'}
   ]);

   const box=panel('伯克希尔 13F 季度持仓变动明细（'+prevQ+' → '+currQ+'）','按市值变动幅度排序，可按变动类型筛选',sB.sec);
   const filter=el('div','','options'),wrap=el('div','','scroll'),t=el('table');
   const h=t.createTHead().insertRow();
   ['公司','CUSIP','变动类型','本期股数','股数变动','变动比例','本期市值（美元）'].forEach(c=>h.append(el('th',c)));
   const tbody=t.createTBody();
   let pick='变动项';
   const cats=[
    ['变动项',cntNew+cntAdd+cntCut+cntExit],
    ['新进',cntNew],['增持',cntAdd],['减持',cntCut],['清仓',cntExit],
    ...(cntMiss?[['数据缺失',cntMiss]]:[]),
    ['全部',bRows.length]
   ];
   function drawDiff(){
    tbody.replaceChildren();
    for(const b of filter.children)b.setAttribute('aria-pressed',String(b.dataset.pick===pick));
    const filtered=bRows.filter(r=>pick==='全部'?true:pick==='变动项'?(r['变动类型']!=='不变'&&r['变动类型']!=='数据缺失'):r['变动类型']===pick);
    if(!filtered.length){
     const tr=tbody.insertRow(),td=el('td','该分类下无持仓记录。','muted-cell');
     td.colSpan=7;tr.append(td);return;
    }
    for(const r of filtered.slice(0,50)){
     const tr=tbody.insertRow();
     const act=r['变动类型']||'—';
     const bCls=(act==='新进'||act==='增持')?'buy':(act==='减持'||act==='清仓')?'sell':act==='数据缺失'?'warn':'';
     const tdCo=el('td',r['公司']||'—');
     const tdCusip=el('td',r['CUSIP']||'—','muted-cell');
     const tdAct=el('td');tdAct.append(el('span',act,'inline-badge'+(bCls?' '+bCls:'')));
     const tdCur=el('td',Number.isFinite(r['本期股数'])?r['本期股数'].toLocaleString('zh-CN'):'—');
     const tdDelta=el('td',Number.isFinite(r['股数变动'])?(r['股数变动']>0?'+':'')+r['股数变动'].toLocaleString('zh-CN'):'—',r['股数变动']>0?'num-up':r['股数变动']<0?'num-down':'muted-cell');
     const tdPct=el('td',Number.isFinite(r['变动比例(%)'])?signedPct(r['变动比例(%)']):'—',r['变动比例(%)']>0?'num-up':r['变动比例(%)']<0?'num-down':'muted-cell');
     const tdVal=el('td',Number.isFinite(r['本期市值'])?'$'+fmt(r['本期市值'],'',0):'—');
     tr.append(tdCo,tdCusip,tdAct,tdCur,tdDelta,tdPct,tdVal);
    }
   }
   for(const [name,cnt] of cats){
    const b=el('button',name+' ('+cnt+')');b.type='button';b.dataset.pick=name;
    b.onclick=()=>{pick=name;drawDiff()};filter.append(b);
   }
   wrap.append(t);box.append(filter,wrap);drawDiff();
  }else if(berkshireDiff?.needsSec){
   const note=el('div','','empty-note');
   note.append('查看伯克希尔（CIK 0001067983）最新两期 SEC 13F-HR 持仓变动（新进 / 增持 / 减持 / 清仓）完全免费免 Key，只需在顶栏「密钥配置」填写 SEC 联系信息（英文名 + 空格 + 邮箱）。 ');
   const cfgBtn=el('button','去填写 SEC 联系信息','ghost-btn');
   cfgBtn.type='button';cfgBtn.onclick=()=>$('#keyBtn').click();
   note.append(cfgBtn);sB.sec.append(note);
  }else{
   sB.sec.append(el('div',berkshireDiff?.error||'暂未获取到伯克希尔 13F 季度变动数据。','empty-note'));
  }

  // Section 3: Form 4 (严格近 90 天窗口)
  const s2=createSection('sec-form4','PART 03','近 90 天 Form 4 高管与内部人交易监控','统计窗口 '+windowRange+' · '+coverageLabel+' · 披露滞后 ≤2 个交易日');
  if(!hasInsiders){
   s2.sec.append(el('div','Form 4 高管交易数据获取失败：'+(insiders.error||'未知错误')+'。请检查网络后刷新，或配置 SEC 联系信息直连官方申报。','empty-note'));
  }else if(iRows.length){
   kpiGrid(s2.sec,[
    {label:'近 90 天申报笔数',value:iRows.length+' 笔',delta:coverageLabel,deltaTone:isSecForm4?'up':'warn',sub:'窗口 '+windowRange+' · 已排除拟售公告',tip:'严格按交易日期筛选近 90 天已成交 Form 4 申报，并已剔除尚未执行的 Form 144 拟售预告。'},
    {label:'近 90 天公开卖出',value:sells.length+' 笔',valTone:sells.length?'down':'',delta:sells.length?'注意区分 10b5-1 计划':'窗口内无卖出',deltaTone:sells.length?'warn':'up',sub:'占近 90 天记录 '+pct(sells.length/iRows.length*100,0),tip:'高管卖出常见于既定 10b5-1 交易计划或行权缴税，需结合金额与持股比例综合判断。'},
    {label:'近 90 天公开买入',value:buys.length+' 笔',valTone:buys.length?'up':'',delta:buys.length?'存在主动增持':'窗口内无公开买入',deltaTone:buys.length?'up':'neutral',sub:'真金白银买入信号更强',tip:'内部人在二级市场自愿购入股票（Buy / 代码 P），通常被视作较强的信心信号。'},
    {label:'行权及其他',value:others+' 笔',delta:'期权行权 / 赠与等',deltaTone:'neutral',sub:'非直接二级市场买卖',tip:'包含期权行权（Option Exercise / 代码 M）等非公开市场买卖变动。'}
   ]);

   const rows=iRows.map(r=>{
    const tx=String(r['交易']||r['代码']||'');
    const isBuy=/buy|purchase/i.test(tx)||String(r['代码']||'').toUpperCase()==='P';
    const isSell=/sale|sell/i.test(tx)||String(r['代码']||'').toUpperCase()==='S';
    const badge=isBuy?'买入':isSell?'卖出':'其他';
    const badgeCls=isBuy?'buy':isSell?'sell':'warn';
    const filing=/^https:\/\//i.test(r['申报']||'')?link('SEC 原文',r['申报']):el('span','—');
    return [
     r['日期']||'—',
     r['姓名']||r['申报人']||'—',
     {text:r['身份']||'—',cls:'muted-cell'},
     {text:tx||'—',badge,badgeCls},
     r['股数']??r['数量']??'—',
     r['每股美元']??r['价格']??'—',
     filing
    ];
   });
   table(s2.sec,'近 90 天 Form 4 内部人交易记录（'+windowRange+'）',['日期','申报人','职务/身份','交易类型','变动股数','每股美元','原始申报'],rows,{sub:isSecForm4?'来源：SEC EDGAR 官方 XML 全量申报，点击「SEC 原文」核查':'来源：Finviz 近 90 日摘录（非全量，填 SEC 联系信息可切换官方全量）',initialLimit:12});
  }else{
   const emptyTxt='在近 90 天统计窗口（'+windowRange+'，'+coverageLabel+'）内未检索到已成交 Form 4 买卖记录'+(insiders.excluded_old?'（已剔除 '+insiders.excluded_old+' 条超期旧记录）':'')+'。注：中概股及部分海外 ADR 属外国私人发行人（Foreign Private Issuer），按 SEC 规则免于提交美股 Form 4，空表属正常现象。';
   const note=el('div',emptyTxt,'empty-note');
   if(!isSecForm4){
    note.append(' ');
    const cfgBtn=el('button','配置 SEC 联系信息查官方全量','ghost-btn');
    cfgBtn.type='button';cfgBtn.onclick=()=>$('#keyBtn').click();
    note.append(cfgBtn);
   }
   s2.sec.append(note);
  }

  return [
   ['13F 披露滞后','机构 13F 持仓在每个季度结束后约 45 天才完成披露，且仅涵盖多头普通股，不含空头、期权对冲及非美股资产，切勿当作今日实时持仓。'],
   ['Form 4 真实含义','内部人买卖需在成交后 2 个工作日内向 SEC 提交 Form 4；系统已自动过滤 Form 144 拟售预告，保留已成交记录并提供 SEC 原始链接。'],
   ['信号误读防范','科技公司高管薪酬高度依赖股权激励，按 10b5-1 预设日程定期减持属常态；研判时应优先关注非常规大额减持或罕见的内部人主动买入。']
  ];
 },

 'sentiment-macro'(bundle){
  const {sentiment,macro}=bundle;
  setSubnav([['sec-sentiment','个股新闻情绪 (FinBERT)'],['sec-macro','美国宏观环境 (FRED)']]);

  const sData=!sentiment.error?sentiment.data:null;
  const mData=!macro.error?macro.data:null;
  const pos=sData?.counts['正面']||0,neg=sData?.counts['负面']||0,totalN=sData?.rows.length||0;
  const net=totalN?((pos-neg)/totalN*100):null;
  const byKey=mData?Object.fromEntries(mData.series.map(s=>[s.key,s])):{};
  const fed=byKey.FEDFUNDS?.values.at(-1),cpi=byKey.CPIAUCSL?.values.at(-1),unemp=byKey.UNRATE?.values.at(-1);

  $('#period').textContent=symbol+' 英文新闻标题舆情（本机 FinBERT）　·　叠加美国宏观利率 / 通胀 / 就业 / GDP 背景（FRED）';

  const moodTxt=net===null?'舆情暂缺':net>=15?'偏乐观':net<=-15?'偏谨慎':'多空均衡';
  const macroParts=[];
  if(Number.isFinite(fed))macroParts.push('基准利率 '+pct(fed));
  if(Number.isFinite(cpi))macroParts.push('CPI 同比 '+pct(cpi));
  if(Number.isFinite(unemp))macroParts.push('失业率 '+pct(unemp));

  const smallSent=sData&&totalN<5;
  const fresh=newsFreshness(sData?.rows);
  const staleNews=Boolean(fresh?.staleNews);
  const hasDirect=Number.isFinite(sData?.directCount);
  const lowRel=hasDirect&&totalN>=5&&(sData.directCount/totalN)<0.4;
  renderTakeaway({
   tone:(Number.isFinite(cpi)&&cpi>2.8)||smallSent||staleNews||lowRel||(net!==null&&net<=-15)?'warn':(net!==null&&net>=15?'up':''),
   pill:'微观舆情 × 宏观背景',
   headline:symbol+' 标题舆情'+moodTxt+(net!==null?'（净情绪 '+signedPct(net,1)+'）':'')+(macroParts.length?'　|　美国宏观：'+macroParts.join(' · '):''),
   body:'将个股短期新闻情绪与美国宏观周期并置观察：FinBERT 仅评估最近最多 30 条英文标题字面语气，不反映正文与预期差；'+(lowRel?'注意：仅 '+sData.directCount+'/'+totalN+' 条标题直接提及 '+symbol+(Number.isFinite(sData.directNet)?'（直接相关净情绪 '+signedPct(sData.directNet,1)+'）':'')+'，其余多为行业/泛板块关联新闻，总净情绪易被大盘稀释；':'')+(staleNews?'注意：最新一条英文新闻发布于 '+fresh.latestText+'（距今已 '+fresh.lagDays+' 天），该期间媒体覆盖稀疏，不代表近期实时舆情；':'')+(smallSent?'当前仅抓取到 '+totalN+' 条英文新闻，样本过少不具统计代表性；':'')+'宏观利率与 CPI 相对 2.0% 目标的偏离度决定整体权益估值水位与贴现率环境。',
   tags:[
    ...(net!==null?[{text:'个股净情绪 '+signedPct(net,1),kind:net>=10?'good':net<=-10?'bad':''}]:[]),
    ...(hasDirect?[{text:'直接相关标题 '+sData.directCount+'/'+totalN,kind:lowRel?'caution':''}]:[]),
    ...(staleNews?[{text:'最新新闻已滞后 '+fresh.lagDays+' 天（'+fresh.latestDate+'），非近一周舆情',kind:'caution'}]:[]),
    ...(smallSent?[{text:'舆情样本偏少（仅 '+totalN+' 条）',kind:'caution'}]:[]),
    ...(Number.isFinite(cpi)?[{text:'CPI 偏离 2% 目标 '+signed(cpi-2,' pct',2),kind:cpi>2.5?'caution':'good'}]:[]),
    ...(Number.isFinite(fed)&&Number.isFinite(cpi)?[{text:'简易实际利率 '+signed(fed-cpi,'%',2),kind:''}]:[]),
    {text:'英文标题推理 + 宏观发布滞后',kind:'caution'}
   ]
  });

  const s1=createSection('sec-sentiment','PART 01',symbol+' 新闻情绪（FinBERT）','最近去重英文新闻标题本机推理');
  renderSentimentSection(s1.sec,sData,sentiment.error);

  const s2=createSection('sec-macro','PART 02','美国宏观环境（FRED）','统一近 3 年时间轴对照（季度 GDP 仅标真实公布期，不外推）');
  renderMacroSection(s2.sec,mData,macro.error);

  return [
   ['新闻情绪口径','使用 ProsusAI FinBERT 的 Xenova ONNX 量化版在本机 CPU 推理，仅对英文标题字面语义做三分类，不向外部上传文本，也不代表短期股价方向。'],
   ['宏观序列来源','全部取自圣路易斯联储 FRED 公开 CSV 序列；CPI 同比按季调物价指数与上年同月之比减一计算，图表内置 2.0% 通胀目标虚线。'],
   ['现实解读提醒','新闻标题存在情绪放大与滞后效应，宏观指标存在 2 周至 1 个月以上发布滞后且可能修正，资本市场通常提前交易预期变化。']
  ];
 },

 backtest(d){
  setSubnav([]);
  const activeDays=d.dates.length;
  const intervals=Math.max(activeDays-1,1);
  const exposure=Number.isFinite(d.exposure)?d.exposure:(d.invested/intervals*100);
  const holdMdd=Number.isFinite(d.holdMdd)?d.holdMdd:Math.min(...d.holdDraw);
  const selectedFeeBps=Number(options.fee_bps||0);
  const serverFeeApplied=Number.isFinite(d.feeBps)&&Math.abs(d.feeBps-selectedFeeBps)<1e-6;
  const estExtraFee=serverFeeApplied?0:(d.trades*(selectedFeeBps/100));
  const netTotal=d.total-estExtraFee;
  const excess=netTotal-d.hold;
  const shortSample=activeDays<120;
  const lowExposure=d.invested<=5||exposure<15;
  const noTrades=d.trades===0;

  $('#period').textContent=d.dates[0]+' 至 '+d.dates.at(-1)+'　·　'+d.fast+' / '+d.slow+' 日均线　·　有效区间 '+activeDays+' 交易日（在市 '+d.invested+' 天，占比 '+pct(exposure,1)+'）';

  let tTone='',pill='策略观察',headline='',body='';
  if(noTrades){
   tTone='warn';pill='全程空仓';
   headline=d.fast+'/'+d.slow+' 日均线在观察期内未触发买入信号，策略全程持现金（0.00%）';
   body='区间内标的买入持有收益为 '+signedPct(d.hold)+'（最大回撤 '+pct(holdMdd)+'）。由于短均线始终未上穿长均线，策略完全规避了下跌，但也意味着零风险敞口，夏普比率无统计学意义。';
  }else if(lowExposure||shortSample){
   tTone='warn';pill='短样本提示';
   headline=(excess>=0?'策略跑赢买入持有 '+signedPct(excess):'策略落后买入持有 '+signedPct(excess))+(lowExposure?'，但 '+pct(100-exposure,1)+' 时间处于空仓避险':'，但当前回测窗口偏短');
   body='区间共 '+activeDays+' 个有效交易日，策略在市 '+d.invested+' 天（占比 '+pct(exposure,1)+'）、调仓 '+d.trades+' 次。'+(lowExposure?'在市天数极少会导致年化夏普被极小波动分母显著放大，切勿将其直接外推为长期实盘收益。':'日线窗口不足半年，仅反映单一阶段行情特征，尚未经历完整牛熊周期检验。');
  }else{
   tTone=excess>=0?'up':'down';pill=excess>=0?'阶段占优':'阶段承压';
   headline='均线择时累计收益 '+signedPct(netTotal)+'，相对买入持有 '+signedPct(excess);
   body='策略最大回撤 '+pct(d.mdd)+'（买入持有 '+pct(holdMdd)+'），区间在市率 '+pct(exposure,1)+'，共执行 '+d.trades+' 次仓位切换。';
  }
  renderTakeaway({
   tone:tTone,pill,headline,body,
   tags:[
    {text:'在市率 '+pct(exposure,1)+'（'+d.invested+'/'+intervals+' 天）',kind:lowExposure?'caution':''},
    {text:'有效样本 '+activeDays+' 交易日',kind:shortSample?'caution':''},
    {text:'超额收益 '+signedPct(excess),kind:excess>0?'good':excess<0?'bad':''},
    {text:selectedFeeBps>0?'单边成本 '+fmt(selectedFeeBps/100,'%',2)+(serverFeeApplied?'（净值已扣）':'（估算口径）'):'理论无摩擦（0% 费率）',kind:selectedFeeBps===0?'caution':''}
   ]
  });

  const sec=$('#sections');
  kpiGrid(sec,[
   {label:'策略区间收益',value:signedPct(netTotal),valTone:tone(netTotal),delta:'较买入持有 '+signedPct(excess),deltaTone:excess>0?'up':excess<0?'down':'neutral',sub:'买入持有 '+signedPct(d.hold),tip:'均线择时策略在有效回测区间内的累计收益率；绿色为正收益，红色为负收益。'},
   {label:'策略最大回撤',value:pct(d.mdd),valTone:d.mdd<-0.005?'down':'',delta:'买入持有 '+pct(holdMdd),deltaTone:d.mdd>holdMdd+0.5?'up':'neutral',sub:d.mdd>=-0.005?'区间内未发生净值回撤':'较前期净值最高点回落幅度',tip:'策略净值从阶段最高点回落至最低点的最大跌幅，0.00% 表示未出现净值回撤。'},
   {label:'年化夏普比率',value:fmt(d.sharpe),valTone:(shortSample||lowExposure)&&Number.isFinite(d.sharpe)?'warn-val':'',delta:noTrades?'零波动无定义':(lowExposure||shortSample?'短样本易失真':'无风险利率 0%'),deltaTone:(noTrades||lowExposure||shortSample)?'warn':'neutral',sub:noTrades?'未触发交易，收益方差为 0':'日收益均值 ÷ 标准差 × √252',tip:'衡量每承担 1 单位年化波动所获得的收益。当有效交易日不足 120 天或在市天数极少时，数值会严重失真。'},
   {label:'在市率与换手',value:pct(exposure,1),delta:'区间换手 '+fmt(d.trades*100,'%',0),deltaTone:d.trades>=6?'warn':'neutral',sub:d.trades+' 次全仓切换 · 持仓 '+d.invested+' 天',tip:'在市率=持仓交易日占比；累计换手=区间内仓位变动绝对值之和，换手越高越容易受费率滑点侵蚀。'}
  ]);

  const events=inferPositionEvents(d);
  const markers=events.map(ev=>{
   const idx=d.dates.indexOf(ev.date);
   if(idx<0)return null;
   const buy=ev.action.includes('买');
   return {name:ev.action,coord:[ev.date,d.strategy[idx]],itemStyle:{color:buy?'#0b7a5e':'#b54234',borderColor:'#fff',borderWidth:2}};
  }).filter(Boolean);

  const btRangeSub='回测区间 '+d.dates[0]+' 至 '+d.dates.at(-1)+'（有效 '+activeDays+' 天，已扣前 '+d.slow+' 日均线预热 / 原始行情 '+d.samples+' 天）';
  const plots=el('div','','plots-grid');sec.append(plots);
  graph(plots,'净值曲线对比（起点 = 100）',d.dates,[['均线策略',d.strategy],['买入持有',d.benchmark]],{
   sub:btRangeSub+(selectedFeeBps>0&&serverFeeApplied?' · 已扣 '+fmt(selectedFeeBps/100,'%',2)+' 单边费率':''),
   refLine:{y:100,label:'起点 100',color:'#8fa5a0'},markers
  });
  graph(plots,'历史回撤对比（%）',d.dates,[['均线策略',d.draw],['买入持有',d.holdDraw]],{
   unit:'%',sub:'回测区间 '+d.dates[0]+' 至 '+d.dates.at(-1)+' · 相对前期最高净值跌幅',refLine:{y:0,label:'0%',color:'#8fa5a0'},yMax:2
  });

  const dGrid=el('div','','detail-grid');sec.append(dGrid);
  const scenarios=Array.isArray(d.costScenarios)&&d.costScenarios.length?d.costScenarios:null;
  const costRows=scenarios?[
   ...scenarios.map(sc=>({
    cls:sc.active?'row-focus':'',
    cells:[
     sc.active?{text:sc.label,badge:'当前',badgeCls:'buy'}:sc.label,
     {text:signedPct(sc.total),cls:tone(sc.total)?'num-'+tone(sc.total):''},
     {text:pct(sc.mdd),cls:sc.mdd<-0.005?'num-down':''},
     pct(exposure,1),
     {text:Math.abs(sc.feeDrag)<0.0005?'0.00%':signedPct(sc.feeDrag),cls:'muted-cell'}
    ]
   })),
   {cells:['买入持有基准（0% 费率，一次性建仓）',{text:signedPct(d.hold),cls:tone(d.hold)?'num-'+tone(d.hold):''},{text:pct(holdMdd),cls:holdMdd<-0.005?'num-down':''},'100.0%',{text:'不扣费基准',cls:'muted-cell'}]}
  ]:[
   {cls:'row-focus',cells:[{text:'当前策略（'+fmt(selectedFeeBps/100,'%',2)+' 单边成本）'},{text:signedPct(netTotal),cls:tone(netTotal)?'num-'+tone(netTotal):''},pct(d.mdd),pct(exposure,1),{text:d.trades?'-'+pct(d.trades*(selectedFeeBps/100)):'0.00%',cls:'muted-cell'}]},
   {cells:['买入持有基准（0% 费率，一次性建仓）',{text:signedPct(d.hold),cls:tone(d.hold)?'num-'+tone(d.hold):''},{text:pct(holdMdd),cls:holdMdd<-0.005?'num-down':''},'100.0%',{text:'不扣费基准',cls:'muted-cell'}]}
  ];
  table(dGrid,'策略对照与交易成本敏感性',['情景','累计收益','最大回撤','在市率','较无摩擦损耗'],costRows,{sub:'各费率均由 bt 引擎基于建仓前初始资产独立重算，与切换顶部费率完全一致'});

  if(events.length){
   const evRows=events.map((ev,idx)=>{
    const isBuy=ev.action.includes('买');
    return [String(idx+1),ev.date,{text:ev.action,badge:isBuy?'多头':'现金',badgeCls:isBuy?'buy':'sell'},Number.isFinite(ev.price)?money(ev.price):{text:'收盘价执行',cls:'muted-cell'},ev.weight+'%'];
   });
   table(dGrid,'调仓信号明细',['#','执行日期','操作方向','参考价格','目标仓位'],evRows,{sub:'信号产生后于下一交易日收盘执行'});
  }else{
   panel('调仓信号明细','信号产生后于下一交易日收盘执行',dGrid).append(el('div','本回测区间内未出现 '+d.fast+' 日均线上穿 '+d.slow+' 日均线的买入信号，策略全程保持现金仓位。','empty-note'));
  }

  return [
   ['样本与执行规则','基于 '+d.samples+' 个复权收盘价（前 '+d.slow+' 个交易日用于均线预热，实际回测 '+activeDays+' 天）。当日收盘确认短均线高于长均线后，于下一交易日收盘全仓持有，否则持有现金。'],
   ['收益与风险指标','回测引擎采用开源 bt 框架计算净值；累计换手为区间仓位变动绝对值之和；年化夏普以日收益均值除以样本标准差再乘 √252（无风险利率假设为 0%）。'],
   ['现实局限与注意','当前窗口仅覆盖数月日线，不含股息税、融资利息与盘中跳空冲击；若在市天数过少，夏普与回撤容易显著美化。历史回测不代表未来实盘收益。']
  ];
 },

 portfolio(d){
  setSubnav([]);
  const n=d.symbols.length;
  const maxWIdx=d.weights.indexOf(Math.max(...d.weights));
  const weightedVol=Number.isFinite(d.weightedVol)?d.weightedVol:d.weights.reduce((acc,w,i)=>acc+(w/100)*d.individual[i],0);
  const divRatio=Number.isFinite(d.diversificationRatio)?d.diversificationRatio:(weightedVol/d.vol);
  const volSaved=weightedVol-d.vol;
  const hasPerf=Number.isFinite(d.totalReturn)&&Array.isArray(d.nav)&&Array.isArray(d.dates);

  let maxPair={a:d.symbols[0],b:d.symbols[1],v:-2};
  for(let y=0;y<n;y++)for(let x=y+1;x<n;x++)if(d.corr[y][x]>maxPair.v)maxPair={a:d.symbols[y],b:d.symbols[x],v:d.corr[y][x]};
  const highCorr=maxPair.v>=0.7,shortSample=d.samples<120;
  const methodLabel={risk:'风险平价（ERC）',hrp:'层次风险平价（HRP）',equal:'等权配置'}[options.method]||options.method;

  $('#period').textContent=d.start+' 至 '+d.end+'　·　'+methodLabel+'　·　'+n+' 只标的 / '+d.samples+' 组共同交易日收益';

  const perfHead=hasPerf
   ?'模拟组合区间收益 '+signedPct(d.totalReturn)+'（等权基准 '+signedPct(d.equalReturn)+'），年化波动率 '+pct(d.vol)+'（分散化系数 '+fmt(divRatio,'×')+'）'
   :'模拟组合年化波动率 '+pct(d.vol)+'，较加权单股平均波动率降低 '+fmt(volSaved,' 个百分点')+'（分散化系数 '+fmt(divRatio,'×')+'）';

  renderTakeaway({
   tone:(highCorr||shortSample)?'warn':(hasPerf&&d.totalReturn>0?'up':''),
   pill:highCorr?'相关性预警':shortSample?'短样本风险提示':'分散化生效',
   headline:perfHead,
   body:'风险平价 / HRP 按风险均衡而非追逐历史涨幅来分配权重。'+(hasPerf?'区间最大回撤 '+pct(d.mdd)+'，年化夏普 '+fmt(d.sharpe)+'；':'')+'组合内相关性最高为 '+maxPair.a+' / '+maxPair.b+'（'+fmt(maxPair.v)+'）。'+(highCorr?'高度正相关在极端下跌时易同步回撤；':'')+(shortSample?'当前仅基于 '+d.samples+' 个共同交易日估算，样本内收益与协方差均不可直接外推为未来表现。':''),
   tags:[
    ...(hasPerf?[{text:'区间收益 '+signedPct(d.totalReturn),kind:d.totalReturn>0?'good':d.totalReturn<0?'bad':''},{text:'组合最大回撤 '+pct(d.mdd),kind:d.mdd<-10?'caution':''}]:[]),
    {text:'降波幅度 -'+fmt(volSaved,' pct'),kind:volSaved>2?'good':''},
    {text:'最高相关 '+maxPair.a+'/'+maxPair.b+' '+fmt(maxPair.v),kind:highCorr?'caution':''},
    {text:'共同样本 '+d.samples+' 天',kind:shortSample?'caution':''}
   ]
  });

  const sec=$('#sections');
  const kpiCards=[];
  if(hasPerf){
   const excessEq=d.totalReturn-d.equalReturn;
   kpiCards.push({
    label:'组合区间收益（样本内）',
    value:signedPct(d.totalReturn),
    valTone:tone(d.totalReturn),
    delta:'等权基准 '+signedPct(d.equalReturn),
    deltaTone:excessEq>0.05?'up':excessEq<-0.05?'down':'neutral',
    sub:'最大回撤 '+pct(d.mdd)+' · 夏普 '+fmt(d.sharpe),
    tip:'按目标权重每日再平衡回算的样本内累计收益（忽略交易费与税费）。风险平价核心目标是控制风险均衡，而非最大化历史收益。'
   });
  }else{
   kpiCards.push({
    label:'最大权重与样本',
    value:pct(d.weights[maxWIdx]),
    delta:d.symbols[maxWIdx],
    deltaTone:'neutral',
    sub:'重启本地服务后解锁收益曲线 · '+d.samples+' 交易日',
    tip:'当前优化方案下单一标的最高模拟资金权重。'
   });
  }
  kpiCards.push(
   {label:'组合年化波动率',value:pct(d.vol),delta:'分散降波 -'+fmt(volSaved,' pct'),deltaTone:volSaved>1?'up':'neutral',sub:'加权单股均值 '+pct(weightedVol),tip:'基于共同交易日收益协方差矩阵年化（×252）得到的组合波动率。'},
   {label:'分散化系数',value:fmt(divRatio,'×'),valTone:divRatio>=1.15?'up':'',delta:divRatio>=1.2?'分散效果明显':'分散程度中等',deltaTone:divRatio>=1.2?'up':'neutral',sub:Number.isFinite(d.equalVol)?'等权波动率 '+pct(d.equalVol):'加权单股波动 ÷ 组合波动',tip:'加权平均个股波动率与组合实际波动率之比，恒 ≥ 1.0×，越高说明分散降险越充分。'},
   {label:'最高两两相关性',value:fmt(maxPair.v),valTone:highCorr?'warn-val':'',delta:maxPair.a+' / '+maxPair.b,deltaTone:highCorr?'warn':'neutral',sub:highCorr?'相关性偏高，同涨同跌风险大':'范围 -1（负相关）至 +1（同步）',tip:'组合内相关性最高的一对标的。极端市场危机下股票间相关性往往迅速向 1 靠拢。'}
  );
  kpiGrid(sec,kpiCards);

  if(hasPerf){
   const navWrap=el('div','','plots-grid single');sec.append(navWrap);
   graph(navWrap,'模拟组合净值走势（起点 = 100）vs 等权基准',d.dates,[[methodLabel,d.nav],['等权基准',d.equalNav]],{
    sub:'样本内每日再平衡净值 · 忽略费率，不代表未来收益',
    refLine:{y:100,label:'起点 100',color:'#8fa5a0'}
   });
  }

  const plots=el('div','','plots-grid');sec.append(plots);
  const data=d.corr.flatMap((row,y)=>row.map((v,x)=>[x,y,v]));
  const ax={...baseAxis,type:'category',data:d.symbols,axisLabel:{interval:0,fontSize:11,color:'#2c4447'}};
  plot(plots,'日收益相关性矩阵',{
   tooltip:{trigger:'item',renderMode:'richText',confine:true,formatter:p=>d.symbols[p.data[0]]+' / '+d.symbols[p.data[1]]+' · 相关系数 '+fmt(p.data[2])},
   grid:{left:56,top:16,right:14,bottom:76},
   xAxis:{...ax,axisLabel:{...ax.axisLabel,rotate:n>4?25:0}},
   yAxis:{...ax,inverse:true},
   visualMap:{min:-1,max:1,precision:2,orient:'horizontal',left:'center',bottom:0,itemWidth:12,itemHeight:140,text:['+1.00 正相关','-1.00 负相关'],textStyle:{fontSize:11,color:'#586f6b'},formatter:v=>Number(v).toFixed(2),inRange:{color:['#c35539','#f1f5f4','#0b6b5c']}},
   series:[{type:'heatmap',data,label:{show:true,formatter:p=>fmt(p.data[2]),fontSize:n>4?10:12},itemStyle:{borderColor:'#fff',borderWidth:2.5}}]
  },false,'越接近 1.00 表示越同涨同跌');
  donut(plots,'模拟资金权重',d.symbols,d.weights,colors,methodLabel+'分配结果');

  const hasIndRet=Array.isArray(d.individualReturn)&&d.individualReturn.length===n;
  const rows=d.symbols.map((s,j)=>{
   const riskPerWeight=d.weights[j]>0.01?(d.contribution[j]/d.weights[j]):null;
   const cells=[
    {text:s,badge:j===maxWIdx?'最大权重':undefined},
    progressCell(d.weights[j])
   ];
   if(hasIndRet){
    const r=d.individualReturn[j];
    cells.push({text:signedPct(r),cls:tone(r)?'num-'+tone(r):'muted-cell'});
   }
   cells.push(
    pct(d.individual[j]),
    progressCell(d.contribution[j],'risk-bar'),
    {text:Number.isFinite(riskPerWeight)?fmt(riskPerWeight,'×'):'—',cls:riskPerWeight>1.4?'num-down':'muted-cell'}
   );
   return cells;
  });
  const cols=hasIndRet
   ?['股票','模拟资金权重','区间收益','个股年化波动','风险贡献占比','风险/权重比']
   :['股票','模拟资金权重','个股年化波动','风险贡献占比','风险/权重比'];
  table(sec,'组合收益与风险拆解（资金权重 vs 风险贡献）',cols,rows,{sub:'对比“投了多少钱”“赚/亏了多少”与“承担了多少总风险”；>1× 表示该股风险密度高于平均'});

  return [
   ['对齐与收益回算','选取所选标的复权收盘价的共同交易日计算日收益率与皮尔逊相关系数；模拟净值按目标权重每日再平衡回算（起点 100），并与等权基准对照。'],
   ['优化算法口径','风险平价（ERC）与层次风险平价（HRP）由 skfolio 开源库求解（仅多头、权重和 100%），只使用波动与相关性、不依赖历史收益率预测，避免过拟合。'],
   ['现实管理提醒','历史相关系数在市场剧烈下跌时往往迅速飙升（尾部相关性上升）；且当前样本仅 '+d.samples+' 个交易日，样本内净值与权重结果仅供研究参考，不构成投资建议。']
  ];
 }
};

// =========================================================================
// Controls, Watchlist & Navigation Lifecycle
// =========================================================================

function controls(){
 const form=$('#params');form.replaceChildren();
 function control(key,title,choices,limits){
  const label=el('label',title),node=el(choices?'select':'input');
  if(choices){for(const [k,v] of Object.entries(choices))node.add(new Option(v,k))}
  else if(limits){node.type='number';node.step='0.1';[node.min,node.max]=limits}
  else node.type='text';
  node.name=key;node.required=true;node.value=options[key];
  label.append(node);form.append(label);
 }
 if(tab==='backtest'){
  control('window','短 / 长均线（交易日）',{'3/10':'3 / 10 日','5/15':'5 / 15 日','10/20':'10 / 20 日'});
  control('fee_bps','单边交易成本（费+滑点）',{'0':'0.00%（无摩擦）','5':'0.05%（低佣）','10':'0.10%（常规参考）','25':'0.25%（高冲击）'});
 }
 if(tab==='portfolio'){
  control('method','配置方法',{risk:'风险平价',hrp:'层次风险平价',equal:'等权配置'});
  const sel=form.querySelector('select[name="method"]');
  if(sel)sel.onchange=()=>{options.method=sel.value;if(portfolioSymbols().length>=2)run()};
  const fillBtn=el('button','代入自选股','ghost-btn');
  fillBtn.type='button';
  fillBtn.onclick=()=>{
   const picks=watchlist.slice(0,6);
   if(picks.length<2){
    $('#message2').className='';
    $('#message2').textContent='自选股目前不足 2 只，请在下方搜索框继续添加标的。';
    return;
   }
   setPortfolioSymbols(picks,true);
  };
  form.append(fillBtn);
 }
 if(form.children.length){
  const btn=el('button','重新计算','main');btn.type='submit';form.append(btn);
 }
 $('#portfolioBar').hidden=tab!=='portfolio';
 if(tab==='portfolio')renderPortfolioBar();
}

function cacheKey(){
 const base={page:tab,symbol};
 if(tab==='research')Object.assign(base,{growth:options.growth,discount:options.discount,terminal:options.terminal});
 else if(tab==='backtest')Object.assign(base,{window:options.window,fee_bps:options.fee_bps});
 else if(tab==='portfolio')Object.assign(base,{symbols:options.symbols,method:options.method});
 return JSON.stringify(base);
}

function renderWatchlist(){
 const bar=$('#watchlistBar');
 bar.replaceChildren(el('span','自选股'));
 for(const s of watchlist){
  const chip=el('span','','watch-chip'+(s===symbol?' active':''));
  const pick=el('button',s);
  pick.type='button';
  pick.onclick=()=>{if(switchDialog.open)switchDialog.close();switchSymbol(s)};
  chip.append(pick);
  if(watchlist.length>1){
   const del=el('button','×','watch-del');
   del.type='button';
   del.title='从自选股移出 '+s;
   del.setAttribute('aria-label','移出 '+s);
   del.onclick=()=>{watchlist=watchlist.filter(x=>x!==s);saveWatchlist();renderWatchlist()};
   chip.append(del);
  }
  bar.append(chip);
 }
 const inList=watchlist.includes(symbol);
 const toggle=$('#watchToggle');
 toggle.textContent=inList?'✓ 已自选':'+ 自选';
 toggle.classList.toggle('saved',inList);
}

function show(r){
 for(const chart of charts)chart.dispose();charts=[];
 $('#sections').replaceChildren();
 $('#workspace').hidden=false;
 $('#message2').className='';
 $('#message2').textContent=(r.warnings||[]).join(' · ');

 const methodCards=pageRenderers[tab](r.data);
 renderMethod(methodCards);
 requestAnimationFrame(()=>charts.forEach(chart=>chart.resize()));

 $('#computedAt').textContent='计算于 '+new Date(r.computed).toLocaleString('zh-CN',{hour12:false});
 const seen=new Set();
 const uniqueSources=(r.sources||[]).filter(s=>{
  const k=s.name+'|'+s.label+'|'+s.url;
  if(seen.has(k))return false;seen.add(k);return true;
 });
 $('#refs').replaceChildren(
  ...uniqueSources.map(s=>{
   const a=link(
    s.name+' · '+s.label+' · '+new Date(s.at).toLocaleString('zh-CN',{hour12:false})+(s.note?' · '+s.note:'')+(s.stale?' · 过期缓存':''),
    s.url,
    'source-chip'+(s.stale?' stale':'')
   );
   if(s.note)a.title='许可与限制：'+s.note;
   return a;
  })
 );
}

async function run(force=false){
 const id=++seq;
 const isPortfolio=tab==='portfolio';
 $('#symbolBadge').hidden=isPortfolio;
 $('#watchToggle').hidden=isPortfolio;
 $('#portfolioBadge').hidden=!isPortfolio;
 $('#symbolBadge').textContent=symbol+' ▾';
 $('#subject').textContent=titles[tab];
 renderWatchlist();

 const homeHref='/?symbol='+encodeURIComponent(symbol);
 $('#brandHome').href=homeHref;
 $('#goHomeLink').href=homeHref;
 const current=new URL(location.href);current.searchParams.set('symbol',symbol);current.hash=tab;history.replaceState(null,'',current);
 for(const b of $('#modules').children)b.setAttribute('aria-pressed',String(b.dataset.tab===tab));

 if(isPortfolio&&portfolioSymbols().length<2){
  const cnt=portfolioSymbols().length;
  clearWorkspaceForMessage('当前仅选了 '+cnt+' 只股票，请在右侧搜索框再添加至少 '+(2-cnt)+' 只即可自动计算组合风险。');
  return;
 }

 const key=cacheKey();
 if(!force&&cache.has(key)){
  show(cache.get(key));
  return;
 }

 for(const chart of charts)chart.dispose();charts=[];
 $('#sections').replaceChildren();
 setSubnav([]);
 $('#workspace').hidden=true;
 $('#message2').className='loading';
 $('#message2').textContent='正在并发加载「'+titles[tab]+'」数据与本地分析，首次加载可能需要数秒…';
 $('#period').textContent='';

 try{
  const status=await (await fetch('/status')).json();
  if(id!==seq)return;
  panelToken=status.token;
  enabledKeys=status.enabled||{};
  if(status.ai)aiConfig=status.ai;
  syncKeyDialog(enabledKeys,aiConfig);
  const r=await pageHandlers[tab](status.token,force);
  if(id!==seq)return;
  if(r.error){$('#message2').className='';$('#message2').textContent=r.error;return}
  cache.set(key,r);
  show(r);
 }catch(e){
  if(id!==seq)return;
  $('#message2').className='';
  $('#message2').textContent='当前页加载失败，请检查本机服务是否运行。';
  const retry=el('button','重试');retry.type='button';retry.onclick=()=>run(true);
  $('#message2').append(retry);
  console.error(e);
 }
}

for(const [id,idx,title,sub] of pagesMeta){
 const button=el('button');
 button.type='button';
 button.dataset.tab=id;
 button.title=title+' · '+sub;
 button.append(el('span',idx,'tab-idx'),el('span',title));
 button.onclick=()=>{tab=id;controls();run();window.scrollTo({top:0,behavior:'smooth'})};
 $('#modules').append(button);
}

const LOCAL_CATALOG=[
 ['NVDA','英伟达','NVIDIA Corporation',['伟达','显卡','算力']],
 ['AAPL','苹果','Apple Inc.',['苹果公司','iphone']],
 ['MSFT','微软','Microsoft Corporation',['微软公司']],
 ['AMZN','亚马逊','Amazon.com Inc.',['aws']],
 ['GOOGL','谷歌 A','Alphabet Inc.',['谷歌','google','alphabet']],
 ['META','Meta / 脸书','Meta Platforms Inc.',['脸书','facebook']],
 ['TSLA','特斯拉','Tesla Inc.',['马斯克']],
 ['SPCX','SpaceX / 太空探索','Space Exploration Technologies Corp.',['spacex','星链','starlink','马斯克','航天']],
 ['AVGO','博通','Broadcom Inc.',['博通公司']],
 ['TSM','台积电','Taiwan Semiconductor',['tsmc','台积']],
 ['AMD','超威半导体','Advanced Micro Devices',['超威']],
 ['INTC','英特尔','Intel Corporation',['英特尔']],
 ['QCOM','高通','Qualcomm Inc.',['高通']],
 ['MU','美光科技','Micron Technology',['美光']],
 ['ARM','Arm 控股','Arm Holdings',['安谋']],
 ['ASML','阿斯麦','ASML Holding',['光刻机']],
 ['MRVL','迈威尔科技','Marvell Technology',['美满']],
 ['SMCI','超微电脑','Super Micro Computer',['超微']],
 ['PLTR','Palantir','Palantir Technologies',['帕兰提尔']],
 ['ORCL','甲骨文','Oracle Corporation',['甲骨文']],
 ['CRM','赛富时','Salesforce Inc.',['salesforce']],
 ['ADBE','奥多比','Adobe Inc.',['adobe']],
 ['NOW','ServiceNow','ServiceNow Inc.',[]],
 ['SNOW','Snowflake','Snowflake Inc.',['雪花']],
 ['CRWD','CrowdStrike','CrowdStrike Holdings',['网安']],
 ['PANW','派拓网络','Palo Alto Networks',['网安']],
 ['NFLX','奈飞','Netflix Inc.',['网飞']],
 ['DIS','迪士尼','Walt Disney Company',['迪斯尼']],
 ['SPOT','Spotify','Spotify Technology',['声田']],
 ['UBER','优步','Uber Technologies',['优步']],
 ['ABNB','爱彼迎','Airbnb Inc.',['民宿']],
 ['SHOP','Shopify','Shopify Inc.',[]],
 ['APP','AppLovin','AppLovin Corporation',[]],
 ['NET','Cloudflare','Cloudflare Inc.',[]],
 ['DELL','戴尔科技','Dell Technologies',['戴尔']],
 ['VRT','维谛技术','Vertiv Holdings',['液冷']],
 ['BRK.B','伯克希尔 B','Berkshire Hathaway',['巴菲特','伯克希尔']],
 ['JPM','摩根大通','JPMorgan Chase',['小摩']],
 ['BAC','美国银行','Bank of America',['美银']],
 ['GS','高盛','Goldman Sachs',['高盛']],
 ['MS','摩根士丹利','Morgan Stanley',['大摩']],
 ['V','Visa / 维萨','Visa Inc.',['维萨']],
 ['MA','万事达','Mastercard Inc.',['万事达']],
 ['PYPL','贝宝','PayPal Holdings',['贝宝']],
 ['COIN','Coinbase','Coinbase Global',[]],
 ['HOOD','Robinhood','Robinhood Markets',['罗宾汉']],
 ['BLK','贝莱德','BlackRock Inc.',['贝莱德']],
 ['LLY','礼来','Eli Lilly',['减肥药']],
 ['NVO','诺和诺德','Novo Nordisk',['减肥药']],
 ['UNH','联合健康','UnitedHealth Group',['医保']],
 ['JNJ','强生','Johnson & Johnson',['强生']],
 ['PFE','辉瑞','Pfizer Inc.',['辉瑞']],
 ['WMT','沃尔玛','Walmart Inc.',['沃尔玛']],
 ['COST','好市多','Costco Wholesale',['开市客']],
 ['MCD','麦当劳','McDonald\'s Corp.',['麦当劳']],
 ['SBUX','星巴克','Starbucks Corp.',['星巴克']],
 ['KO','可口可乐','Coca-Cola Company',['可乐']],
 ['NKE','耐克','NIKE Inc.',['耐克']],
 ['XOM','埃克森美孚','Exxon Mobil',['美孚']],
 ['BA','波音','Boeing Company',['波音']],
 ['LMT','洛克希德马丁','Lockheed Martin',['军工']],
 ['RKLB','Rocket Lab','Rocket Lab USA',['火箭实验室']],
 ['IONQ','IonQ 量子','IonQ Inc.',['量子']],
 ['BABA','阿里巴巴','Alibaba Group',['阿里']],
 ['PDD','拼多多','PDD Holdings',['temu']],
 ['JD','京东','JD.com Inc.',['京东']],
 ['BIDU','百度','Baidu Inc.',['百度']],
 ['NIO','蔚来','NIO Inc.',['蔚来']],
 ['XPEV','小鹏汽车','XPeng Inc.',['小鹏']],
 ['LI','理想汽车','Li Auto Inc.',['理想']],
 ['FUTU','富途控股','Futu Holdings',['富途']],
 ['BILI','哔哩哔哩','Bilibili Inc.',['b站']],
 ['SPY','标普 500 ETF','SPDR S&P 500 ETF',['标普500']],
 ['VOO','先锋标普 500','Vanguard S&P 500 ETF',['标普500']],
 ['QQQ','纳指 100 ETF','Invesco QQQ Trust',['纳指']],
 ['SOXX','费城半导体 ETF','iShares Semiconductor ETF',['半导体']],
 ['TLT','20年美债 ETF','iShares 20+ Year Treasury',['美债']],
 ['GLD','黄金 ETF','SPDR Gold Shares',['黄金']]
];

function editDist(a,b){
 if(a===b)return 0;
 const prev=Array.from({length:b.length+1},(_,i)=>i);
 for(let i=1;i<=a.length;i++){
  let ul=prev[0];prev[0]=i;
  for(let j=1;j<=b.length;j++){
   const tmp=prev[j];
   prev[j]=Math.min(prev[j]+1,prev[j-1]+1,ul+(a[i-1]===b[j-1]?0:1));
   ul=tmp;
  }
 }
 return prev[b.length];
}

function localSearch(query,limit=7){
 const q=(query||'').trim();
 if(!q)return LOCAL_CATALOG.slice(0,limit).map(([sym,zh,en])=>({symbol:sym,zh,en,reason:'热门标的'}));
 const ql=q.toLowerCase(),qu=q.toUpperCase();
 const ascii=/^[\x00-\x7F]+$/.test(ql);
 const out=[];
 for(const [sym,zh,en,aliases] of LOCAL_CATALOG){
  const sl=sym.toLowerCase(),zl=zh.toLowerCase(),el_=en.toLowerCase();
  let score=0,reason='';
  if(sym===qu){score=100;reason='精确代码'}
  else if(sym.startsWith(qu)){score=93-Math.min(sym.length-qu.length,5);reason='代码前缀'}
  else if(zl===ql){score=96;reason='中文名匹配'}
  else if(zl.includes(ql)){score=90;reason='中文名匹配'}
  else if(aliases.some(a=>a.toLowerCase()===ql)){score=92;reason='常用简称'}
  else if(aliases.some(a=>a.toLowerCase().includes(ql))){score=85;reason='相关别名'}
  else if(el_.includes(ql)){score=el_.startsWith(ql)?87:82;reason='英文名匹配'}
  else if(ql.length>=2&&sl.includes(ql)){score=78;reason='代码包含'}
  else if(ascii&&ql.length>=2){
   const d=editDist(sl,ql);
   if(d<=1&&sl.length>=2){score=75;reason='猜你想搜（拼写相近）'}
   else if(d===2&&ql.length>=4){score=67;reason='猜你想搜（拼写相近）'}
   else{
    for(const w of el_.split(/[^a-z0-9]+/)){
     if(w.length>=3&&editDist(w,ql)<=Math.max(1,Math.floor(w.length/3))){score=66;reason='猜你想搜（英文相近）';break}
    }
   }
  }else if(!ascii&&ql.length>=2){
   const common=[...new Set(ql)].filter(ch=>zl.includes(ch)).length;
   if(common>=Math.max(1,Math.ceil(ql.length*0.6))){score=68+common*3;reason='猜你想搜（中文相近）'}
  }
  if(score>0)out.push({score,symbol:sym,zh,en,reason});
 }
 out.sort((a,b)=>b.score-a.score||a.symbol.length-b.symbol.length);
 return out.slice(0,limit);
}

function attachTickerSuggest(input,box,onPick){
 let items=[],active=-1,reqId=0;
 function hide(){box.hidden=true;active=-1}
 function draw(q){
  box.replaceChildren();
  const head=el('div','','suggest-head');
  head.append(el('span',q?'猜你想搜 · 代码/中英文/纠错':'热门美股速选'),el('span','↑↓ · ↵'));
  box.append(head);
  if(!items.length){
   box.append(el('div','未找到相近标的，可直接输入准确美股代码（如 NVDA）','suggest-empty'));
   box.hidden=false;return;
  }
  const list=el('div','','suggest-list');
  items.forEach((it,i)=>{
   const btn=el('button','','suggest-item'+(i===active?' active':''));
   btn.type='button';
   const left=el('div','','suggest-left');
   const names=el('div','','suggest-names');
   names.append(el('span',it.zh||it.en||it.symbol,'suggest-zh'));
   if(it.en&&it.zh)names.append(el('span',it.en,'suggest-en'));
   left.append(el('span',it.symbol,'suggest-sym'),names);
   const isFuzzy=String(it.reason||'').includes('猜你想搜');
   btn.append(left,el('span',it.reason||'',isFuzzy?'suggest-tag fuzzy':'suggest-tag'));
   btn.onmousedown=e=>{e.preventDefault();hide();onPick(it.symbol)};
   list.append(btn);
  });
  box.append(list);
  box.hidden=false;
 }
 async function querySuggest(){
  const id=++reqId,q=input.value.trim();
  items=localSearch(q,7);
  active=items.length?0:-1;
  draw(q);
  if(!q)return;
  try{
   const r=await fetch('/search?q='+encodeURIComponent(q));
   if(!r.ok||id!==reqId)return;
   const data=await r.json();
   if(id!==reqId||!Array.isArray(data.items)||!data.items.length)return;
   items=data.items;active=0;draw(q);
  }catch{}
 }
 input.addEventListener('focus',querySuggest);
 input.addEventListener('input',querySuggest);
 input.addEventListener('blur',()=>setTimeout(hide,140));
 input.addEventListener('keydown',e=>{
  if(box.hidden||!items.length)return;
  if(e.key==='ArrowDown'){e.preventDefault();active=(active+1)%items.length;draw(input.value.trim())}
  else if(e.key==='ArrowUp'){e.preventDefault();active=(active-1+items.length)%items.length;draw(input.value.trim())}
  else if(e.key==='Escape'){hide()}
  else if(e.key==='Enter'&&active>=0){
   const raw=input.value.trim().toUpperCase();
   const exact=valid(raw)&&items.some(x=>x.symbol===raw);
   if(!exact){e.preventDefault();const picked=items[active].symbol;hide();onPick(picked)}
  }
 });
 return {
  hide,
  resolve(raw){
   const s=(raw||'').trim();
   if(valid(s.toUpperCase()))return s.toUpperCase();
   const matches=localSearch(s,3);
   if(matches.length&&matches[0].score>=82)return matches[0].symbol;
   if(matches.length){items=matches;active=0;draw(s);input.focus();return ''}
   return '';
  }
 };
}

function attachMultiSuggest(input,box,{onPick,excludeList=null}){
 let items=[],active=-1,reqId=0;
 function hide(){box.hidden=true;active=-1}
 function parseParts(){
  const raw=input.value.replaceAll('，',',');
  const parts=raw.split(',');
  const current=(parts.pop()||'').trim();
  const prefix=parts.map(x=>x.trim().toUpperCase()).filter(valid);
  return {prefix,current};
 }
 function filterExcluded(list,prefix){
  const skip=new Set([...prefix,...(excludeList?excludeList():[])]);
  return list.filter(it=>!skip.has(it.symbol));
 }
 function draw(q){
  box.replaceChildren();
  const head=el('div','','suggest-head');
  head.append(el('span',q?'猜你想搜 · 代码/中英文/纠错':'热门美股速选 · 点击即添加'),el('span','↑↓ · ↵'));
  box.append(head);
  if(!items.length){
   box.append(el('div','未找到相近标的，可直接输入美股代码后用逗号分隔','suggest-empty'));
   box.hidden=false;return;
  }
  const list=el('div','','suggest-list');
  items.forEach((it,i)=>{
   const btn=el('button','','suggest-item'+(i===active?' active':''));
   btn.type='button';
   const left=el('div','','suggest-left');
   const names=el('div','','suggest-names');
   names.append(el('span',it.zh||it.en||it.symbol,'suggest-zh'));
   if(it.en&&it.zh)names.append(el('span',it.en,'suggest-en'));
   left.append(el('span',it.symbol,'suggest-sym'),names);
   const isFuzzy=String(it.reason||'').includes('猜你想搜');
   btn.append(left,el('span',it.reason||'',isFuzzy?'suggest-tag fuzzy':'suggest-tag'));
   btn.onmousedown=e=>{
    e.preventDefault();
    const {prefix}=parseParts();
    hide();
    onPick(it.symbol,prefix);
   };
   list.append(btn);
  });
  box.append(list);
  box.hidden=false;
 }
 async function querySuggest(){
  const id=++reqId,{prefix,current}=parseParts();
  items=filterExcluded(localSearch(current,8),prefix).slice(0,7);
  active=items.length?0:-1;
  draw(current);
  if(!current)return;
  try{
   const r=await fetch('/search?q='+encodeURIComponent(current));
   if(!r.ok||id!==reqId)return;
   const data=await r.json();
   if(id!==reqId||!Array.isArray(data.items)||!data.items.length)return;
   items=filterExcluded(data.items,prefix).slice(0,7);
   active=items.length?0:-1;
   draw(current);
  }catch{}
 }
 input.addEventListener('focus',querySuggest);
 input.addEventListener('input',querySuggest);
 input.addEventListener('blur',()=>setTimeout(hide,140));
 input.addEventListener('keydown',e=>{
  if(box.hidden||!items.length)return;
  if(e.key==='ArrowDown'){e.preventDefault();active=(active+1)%items.length;draw(parseParts().current)}
  else if(e.key==='ArrowUp'){e.preventDefault();active=(active-1+items.length)%items.length;draw(parseParts().current)}
  else if(e.key==='Escape'){hide()}
  else if(e.key==='Enter'&&active>=0){
   const {prefix,current}=parseParts();
   const curUp=current.toUpperCase();
   const exact=!current||(valid(curUp)&&items.some(x=>x.symbol===curUp));
   if(!exact){e.preventDefault();const picked=items[active].symbol;hide();onPick(picked,prefix)}
  }
 });
 return {hide};
}

function resolveMultiTokens(raw){
 const parts=String(raw||'').replaceAll('，',',').split(/[,;\s；]+/).map(x=>x.trim()).filter(Boolean);
 const out=[];
 for(const tok of parts){
  const up=tok.toUpperCase();
  if(valid(up)){out.push(up);continue}
  const m=localSearch(tok,1);
  if(m.length&&m[0].score>=75)out.push(m[0].symbol);
  else out.push(up);
 }
 return [...new Set(out)].join(',');
}

const switchDialog=$('#switchDialog');
const tickerSuggest=attachTickerSuggest($('#ticker'),$('#tickerSuggest'),sym=>{
 switchDialog.close();
 switchSymbol(sym);
});

$('#symbolBadge').onclick=()=>{
 $('#ticker').value=symbol;
 switchDialog.showModal();
 $('#ticker').select();
};
$('#switchClose').onclick=()=>switchDialog.close();
switchDialog.onclick=e=>{if(e.target===switchDialog)switchDialog.close()};

$('#ticker').value=symbol;
$('#ticker').oninput=e=>e.target.setCustomValidity('');

function switchSymbol(s){
 if(!valid(s))return;
 symbol=s;
 $('#ticker').value=s;
 controls();
 run();
}

$('#tickerForm').onsubmit=e=>{
 e.preventDefault();
 const input=$('#ticker'),resolved=tickerSuggest.resolve(input.value);
 if(!resolved){
  if($('#tickerSuggest').hidden){
   input.setCustomValidity('请输入美股代码或中英文名称（如 NVDA / 英伟达）');
   input.reportValidity();
  }
  return;
 }
 tickerSuggest.hide();
 switchDialog.close();
 if(!$('#params').reportValidity())return;
 for(const [key,value] of new FormData($('#params')))options[key]=value;
 switchSymbol(resolved);
};

$('#watchToggle').onclick=()=>{
 if(watchlist.includes(symbol)){
  if(watchlist.length>1)watchlist=watchlist.filter(x=>x!==symbol);
 }else{
  watchlist=[symbol,...watchlist].slice(0,12);
 }
 saveWatchlist();
 renderWatchlist();
};

$('#params').onsubmit=e=>{
 e.preventDefault();
 for(const [key,value] of new FormData(e.target)){
  if(key==='symbols'){
   const resolved=resolveMultiTokens(value);
   options[key]=resolved;
   const inp=e.target.querySelector('input[name="symbols"]');
   if(inp)inp.value=resolved;
  }else options[key]=value;
 }
 run();
};

$('#refreshBtn').onclick=()=>{cache.delete(cacheKey());run(true)};
window.addEventListener('resize',()=>charts.forEach(chart=>chart.resize()));
window.addEventListener('hashchange',()=>{
 const mapped=hashAliases[location.hash.slice(1)];
 if(mapped&&mapped!==tab){tab=mapped;controls();run()}
});

function syncKeyDialog(enabled,ai=aiConfig){
 const secretKeys=['OLLAMA_API_KEY','FMP_API_KEY','FRED_API_KEY','SEC_USER_AGENT'];
 const saved=secretKeys.filter(k=>enabled[k]).length;
 $('#keyBtn').textContent='密钥配置 ('+saved+'/'+secretKeys.length+')';
 const box=$('#keyInputs');
 box.replaceChildren();
 for(const [key,title,desc,href] of keyFields){
  const div=el('div','','field'),label=el('label',title,'label'),p=el('p',desc);
  label.htmlFor='dlg_'+key;
  const isPlain=key==='OLLAMA_BASE_URL'||key==='OLLAMA_MODEL';
  const curVal=key==='OLLAMA_BASE_URL'?ai.base_url:key==='OLLAMA_MODEL'?ai.model:'';
  if(isPlain)label.append(el('span',curVal,'tag ok'));
  else label.append(el('span',enabled[key]?'已保存':'未填写',enabled[key]?'tag ok':'tag'));
  if(href)p.append(' ',link('获取 Key',href));
  const input=el('input');
  input.id='dlg_'+key;
  input.type=(key==='SEC_USER_AGENT'||isPlain)?'text':'password';
  input.placeholder=isPlain?curVal:(enabled[key]?'留空保留原值':key==='SEC_USER_AGENT'?'Name you@example.com':'粘贴 API Key');
  input.autocomplete='off';input.maxLength=512;input.spellcheck=false;
  div.append(label,p,input);
  if(!isPlain&&enabled[key]){
   const clear=el('label','','foot clear-row'),check=el('input');
   check.type='checkbox';check.id='dlg_clear_'+key;
   clear.append(check,' 保存时清除此项');
   div.append(clear);
  }
  box.append(div);
 }
}

const keyDialog=$('#keyDialog');
$('#keyBtn').onclick=async()=>{
 $('#keyMsg').textContent='';
 try{
  const status=await (await fetch('/status')).json();
  panelToken=status.token;
  if(status.ai)aiConfig=status.ai;
  syncKeyDialog(status.enabled||{},aiConfig);
 }catch{}
 keyDialog.showModal();
};
$('#keyClose').onclick=()=>keyDialog.close();
keyDialog.onclick=e=>{if(e.target===keyDialog)keyDialog.close()};

$('#keyForm').onsubmit=async e=>{
 e.preventDefault();
 const set={},clear=[],btn=e.target.querySelector('button[type=submit]');
 for(const [key] of keyFields){
  const v=$('#dlg_'+key).value.trim();
  if(v)set[key]=v;
  if($('#dlg_clear_'+key)?.checked)clear.push(key);
 }
 btn.disabled=true;
 try{
  const r=await postJson('/settings',{set,clear},panelToken);
  if(r.error){$('#keyMsg').textContent=r.error;return}
  e.target.reset();
  const status=await (await fetch('/status')).json();
  panelToken=status.token;
  enabledKeys=status.enabled||{};
  if(status.ai)aiConfig=status.ai;
  syncKeyDialog(enabledKeys,aiConfig);
  cache.clear();
  $('#keyMsg').textContent='已保存至 .env，可刷新当前页生效。';
 }catch{
  $('#keyMsg').textContent='保存未确认，请检查本机服务。';
 }finally{
  btn.disabled=false;
 }
};

const autoDialog=$('#autoDialog');
let currentReportName='',currentReportMd='',showRawReport=false;

function appendInlineMd(parent,text){
 const re=/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)]+\))/g;
 let last=0,m;
 while((m=re.exec(text))!==null){
  if(m.index>last)parent.append(document.createTextNode(text.slice(last,m.index)));
  const tok=m[0];
  if(tok.startsWith('**')){
   parent.append(el('strong',tok.slice(2,-2)));
  }else if(tok.startsWith('`')){
   const inner=tok.slice(1,-1);
   const cls=inner.startsWith('正面')?'sent-pos':inner.startsWith('负面')?'sent-neg':'';
   parent.append(el('code',inner,cls));
  }else{
   const lm=/^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/.exec(tok);
   if(lm)parent.append(link(lm[1],lm[2]));
   else parent.append(document.createTextNode(tok));
  }
  last=re.lastIndex;
 }
 if(last<text.length)parent.append(document.createTextNode(text.slice(last)));
}

function renderMarkdownReport(md,container){
 container.replaceChildren();
 const lines=String(md||'').split(/\r?\n/);
 let i=0;
 while(i<lines.length){
  const line=lines[i];
  if(!line.trim()){i++;continue}
  if(line.startsWith('# ')){
   const h=el('h1');appendInlineMd(h,line.slice(2).trim());container.append(h);i++;continue;
  }
  if(line.startsWith('## ')){
   const h=el('h2');appendInlineMd(h,line.slice(3).trim());container.append(h);i++;continue;
  }
  if(line.startsWith('### ')){
   const h=el('h3');appendInlineMd(h,line.slice(4).trim());container.append(h);i++;continue;
  }
  if(line.startsWith('> ')){
   const bq=el('blockquote');
   while(i<lines.length&&lines[i].startsWith('> ')){
    const p=el('p');appendInlineMd(p,lines[i].slice(2).trim());bq.append(p);i++;
   }
   container.append(bq);continue;
  }
  if(line.startsWith('|')&&i+1<lines.length&&/^\|[\s:|-]+\|$/.test(lines[i+1].trim())){
   const parseRow=s=>s.trim().replace(/^\|/,'').replace(/\|$/,'').split('|').map(c=>c.trim());
   const headers=parseRow(line);
   i+=2;
   const wrap=el('div','','scroll'),t=el('table');
   const hr=t.createTHead().insertRow();
   headers.forEach(c=>hr.append(el('th',c)));
   const tb=t.createTBody();
   while(i<lines.length&&lines[i].trim().startsWith('|')){
    const cells=parseRow(lines[i]);
    const tr=tb.insertRow();
    cells.forEach((c,ci)=>{
     const td=el('td');
     const plain=c.replace(/\*\*/g,'').trim();
     if(ci>0&&/^\+\d[\d.,]*%/.test(plain))td.className='num-up';
     else if(ci>0&&/^-\d[\d.,]*%/.test(plain))td.className='num-down';
     appendInlineMd(td,c);
     tr.append(td);
    });
    i++;
   }
   wrap.append(t);container.append(wrap);continue;
  }
  if(/^\s*-\s+/.test(line)){
   const ul=el('ul');
   while(i<lines.length&&/^\s*-\s+/.test(lines[i])){
    const li=el('li');appendInlineMd(li,lines[i].replace(/^\s*-\s+/,''));ul.append(li);i++;
   }
   container.append(ul);continue;
  }
  const p=el('p');appendInlineMd(p,line);container.append(p);i++;
 }
}

function syncReportView(){
 const hasDoc=Boolean(currentReportMd);
 $('#reportTools').hidden=!hasDoc;
 $('#reportRich').hidden=!hasDoc||showRawReport;
 $('#reportPreview').hidden=!hasDoc||!showRawReport;
 $('#reportModeBtn').textContent=showRawReport?'排版阅读':'查看源码';
}

function renderAutoWatchlist(){
 const box=$('#autoWatchChips');
 if(!box)return;
 box.replaceChildren();
 $('#autoWatchCount').textContent=watchlist.length+' 只';
 for(const s of watchlist){
  const chip=el('span','','watch-chip'+(s===symbol?' active':''));
  const label=el('button',s);
  label.type='button';
  label.title='点击切换当前研究标的为 '+s;
  label.onclick=()=>{autoDialog.close();switchSymbol(s)};
  chip.append(label);
  if(watchlist.length>1){
   const del=el('button','×','watch-del');
   del.type='button';
   del.title='从日报自选股移出 '+s;
   del.setAttribute('aria-label','移出 '+s);
   del.onclick=async()=>{
    await updateWatchlistServer(watchlist.filter(x=>x!==s));
   };
   chip.append(del);
  }
  box.append(chip);
 }
}

async function updateWatchlistServer(nextList){
 const cleaned=[...new Set(nextList.filter(valid))].slice(0,20);
 if(!cleaned.length){$('#autoMsg').textContent='至少保留 1 只自选股。';return}
 try{
  if(!panelToken){
   const st=await (await fetch('/status')).json();
   panelToken=st.token;
  }
  const r=await postJson('/watchlist',{symbols:cleaned},panelToken);
  if(r.error){$('#autoMsg').textContent=r.error;return}
  watchlist=r.symbols||cleaned;
  try{localStorage.setItem(WATCH_KEY,JSON.stringify(watchlist))}catch{}
  renderWatchlist();
  renderAutoWatchlist();
  $('#autoMeta').textContent='时区：America/New_York (美东时间) · 已同步至本机 watchlist.json：'+watchlist.join(', ');
  $('#autoMsg').textContent='自选股已更新为：'+watchlist.join(', ')+'（点击「一键全量更新并生成日报」即按新名单更新并出报）。';
 }catch{
  $('#autoMsg').textContent='保存自选股失败，请检查本机服务。';
 }
}

function renderPortfolioBar(){
 const list=portfolioSymbols();
 const box=$('#portfolioChips');
 if(!box)return;
 box.replaceChildren();
 for(const s of list){
  const chip=el('span','','watch-chip active');
  const lbl=el('button',s);
  lbl.type='button';
  lbl.title='查看 '+s+' 个股研究';
  lbl.onclick=()=>{tab='research';symbol=s;controls();run()};
  const del=el('button','×','watch-del');
  del.type='button';
  del.title='从组合移出 '+s;
  del.setAttribute('aria-label','移出 '+s);
  del.onclick=()=>setPortfolioSymbols(list.filter(x=>x!==s),true);
  chip.append(lbl,del);
  box.append(chip);
 }
 const badge=$('#portfolioCount');
 badge.textContent=list.length+' / 6';
 badge.className=list.length<2?'tag warn':'tag ok';
 const inp=$('#portfolioAddInput');
 inp.disabled=list.length>=6;
 inp.placeholder=list.length>=6?'已达 6 只上限，点胶囊 × 可替换':'+ 搜代码或中英文名添加（如 台积电 / AVGO）';
}

attachMultiSuggest($('#portfolioAddInput'),$('#portfolioAddSuggest'),{
 excludeList:portfolioSymbols,
 onPick(sym){
  $('#portfolioAddInput').value='';
  const cur=portfolioSymbols();
  if(cur.length>=6||cur.includes(sym))return;
  setPortfolioSymbols([...cur,sym],true);
 }
});
$('#portfolioAddInput').addEventListener('keydown',e=>{
 if(e.key!=='Enter')return;
 const raw=$('#portfolioAddInput').value.trim();
 if(!raw)return;
 e.preventDefault();
 const cur=portfolioSymbols();
 if(cur.length>=6)return;
 const up=raw.toUpperCase();
 let picked=valid(up)?up:'';
 if(!picked){
  const m=localSearch(raw,1);
  if(m.length&&m[0].score>=75)picked=m[0].symbol;
 }
 if(picked&&!cur.includes(picked)){
  $('#portfolioAddInput').value='';
  setPortfolioSymbols([...cur,picked],true);
 }
});

attachMultiSuggest($('#autoWatchInput'),$('#autoWatchSuggest'),{
 excludeList:()=>watchlist,
 async onPick(sym){
  $('#autoWatchInput').value='';
  await updateWatchlistServer([...watchlist,sym]);
 }
});

$('#autoWatchForm').onsubmit=async e=>{
 e.preventDefault();
 const raw=$('#autoWatchInput').value.trim();
 if(!raw)return;
 const tokens=raw.split(/[,，\s;；]+/).map(x=>x.trim()).filter(Boolean);
 const added=[],invalid=[];
 for(const tok of tokens){
  const up=tok.toUpperCase();
  if(valid(up)){added.push(up);continue}
  const m=localSearch(tok,1);
  if(m.length&&m[0].score>=75){added.push(m[0].symbol)}
  else invalid.push(tok);
 }
 if(!added.length){
  $('#autoMsg').textContent='未识别到有效股票代码：'+invalid.join('、')+'（请输入美股代码或常见中英文名）';
  return;
 }
 $('#autoWatchInput').value='';
 await updateWatchlistServer([...watchlist,...added]);
 if(invalid.length){
  $('#autoMsg').textContent+='（未识别项已忽略：'+invalid.join('、')+'）';
 }
};

function renderAutomation(snap){
 if(Array.isArray(snap.watchlist)&&snap.watchlist.length){
  watchlist=[...new Set(snap.watchlist.filter(valid))];
  try{localStorage.setItem(WATCH_KEY,JSON.stringify(watchlist))}catch{}
  renderWatchlist();
 }
 renderAutoWatchlist();
 const schedTxt=snap.scheduler_active?'定时调度运行中（美东盘后自动执行，睡眠唤醒自动补跑）':'定时调度未启动';
 $('#autoMeta').textContent=schedTxt+' · 自选股：'+watchlist.join(', ');
 if(snap.warning&&!$('#autoMsg').textContent)$('#autoMsg').textContent='⚠ '+snap.warning;
 const doneCnt=(snap.jobs||[]).filter(j=>j.last_run).length;
 const sumEl=$('#autoJobsSummary');
 if(sumEl){
  const nextDaily=(snap.jobs||[]).find(j=>j.id==='daily_report')?.next_run;
  const nextTxt=nextDaily?' · 下次自动出报 '+new Date(nextDaily).toLocaleString('zh-CN',{hour12:false}):'';
  sumEl.textContent='后台定时任务与状态（'+doneCnt+'/'+snap.jobs.length+' 已运行'+(snap.scheduler_active?' · 自动定时已开启':'') +nextTxt+' · 点击展开 / 收起）';
 }
 const jBox=$('#autoJobs');
 jBox.replaceChildren();
 for(const j of snap.jobs){
  const row=el('div','','auto-job');
  const main=el('div','','auto-job-main');
  const head=el('div','','auto-job-head');
  const tagCls=j.status==='ok'?'tag ok':j.status==='partial'||j.status==='error'?'tag warn':'tag';
  const tagTxt=j.status==='ok'?'成功':j.status==='partial'?'部分降级':j.status==='error'?'失败':'待运行';
  head.append(el('strong',j.name),el('span',j.schedule,'tag'),el('span',tagTxt,tagCls));
  const last=j.last_run?'最近：'+new Date(j.last_run).toLocaleString('zh-CN',{hour12:false})+' · ':'';
  const next=j.next_run?' · 下次定时：'+new Date(j.next_run).toLocaleString('zh-CN',{hour12:false}):'';
  main.append(head,el('span',last+j.summary+next,'auto-job-sub'));
  if(Array.isArray(j.warnings)&&j.warnings.length){
   const preview=j.warnings.slice(0,2).join('；')+(j.warnings.length>2?'（共 '+j.warnings.length+' 项）':'');
   main.append(el('span','⚠ '+preview,'auto-job-sub'));
  }
  const runBtn=el('button','立即执行','ghost-btn');
  runBtn.type='button';
  runBtn.onclick=()=>triggerJob(j.id,runBtn);
  row.append(main,runBtn);
  jBox.append(row);
 }
 const rBox=$('#autoReports');
 rBox.replaceChildren();
 if(!snap.reports.length){
  rBox.append(el('span','尚无已生成的日报，点击上方「一键全量更新并生成日报」即可同步全套数据并产出最新日报。','muted-cell'));
  currentReportMd='';currentReportName='';syncReportView();
 }else{
  snap.reports.forEach((rep,idx)=>{
   const b=el('button',rep.name);
   b.type='button';
   b.onclick=()=>openReport(rep.name,b);
   rBox.append(b);
   if(idx===0&&!currentReportName)openReport(rep.name,b);
  });
 }
}

async function loadAutomation(){
 $('#autoMsg').textContent='';
 try{
  const r=await fetch('/automation');
  if(!r.ok)throw Error('needs_restart');
  const snap=await r.json();
  renderAutomation(snap);
 }catch{
  $('#autoJobs').replaceChildren(el('div','当前运行中的本地服务尚未加载 P4 路由；重启一次本地服务（或终端执行 .venv/bin/python -m src.scheduler --run-now）即可启用网页内一键出报与定时监控。','empty-note'));
  $('#autoReports').replaceChildren();
  currentReportMd='';currentReportName='';syncReportView();
 }
}

async function openReport(name,btn){
 for(const b of $('#autoReports').children)b.setAttribute('aria-pressed',String(b===btn));
 currentReportName=name;
 $('#reportTools').hidden=false;
 $('#reportRich').hidden=showRawReport;
 $('#reportPreview').hidden=!showRawReport;
 $('#reportRich').replaceChildren(el('div','正在读取 '+name+' …','empty-note'));
 $('#reportPreview').textContent='正在读取 '+name+' …';
 try{
  const r=await (await fetch('/report?name='+encodeURIComponent(name))).json();
  currentReportMd=r.error||r.markdown||'';
  $('#reportPreview').textContent=currentReportMd;
  renderMarkdownReport(currentReportMd,$('#reportRich'));
  syncReportView();
 }catch{
  currentReportMd='';
  $('#reportRich').replaceChildren(el('div','读取报告失败。','empty-note'));
 }
}

$('#reportModeBtn').onclick=()=>{showRawReport=!showRawReport;syncReportView()};
$('#reportCopyBtn').onclick=async()=>{
 if(!currentReportMd)return;
 try{
  await navigator.clipboard.writeText(currentReportMd);
  const b=$('#reportCopyBtn');b.textContent='已复制 ✓';
  setTimeout(()=>{b.textContent='复制 Markdown'},1500);
 }catch{}
};
$('#reportDownloadBtn').onclick=()=>{
 if(!currentReportMd||!currentReportName)return;
 const blob=new Blob([currentReportMd],{type:'text/markdown;charset=utf-8'});
 const href=URL.createObjectURL(blob);
 const a=document.createElement('a');a.href=href;a.download=currentReportName;a.click();
 setTimeout(()=>URL.revokeObjectURL(href),1000);
};
$('#reportDeleteBtn').onclick=async()=>{
 if(!currentReportName)return;
 const target=currentReportName;
 try{
  if(!panelToken){
   const st=await (await fetch('/status')).json();
   panelToken=st.token;
  }
  const r=await postJson('/report/delete',{name:target},panelToken);
  if(r.error){$('#autoMsg').textContent=r.error;return}
  currentReportName='';currentReportMd='';
  renderAutomation(r.snapshot);
  $('#autoMsg').textContent='已删除旧日报：'+target;
 }catch{
  $('#autoMsg').textContent='删除失败，请检查本机服务。';
 }
};

async function triggerJob(jobId,btn){
 btn.disabled=true;
 $('#autoMsg').textContent=jobId==='run_all'
  ?'正在一键全量更新（行情 → Form 4 → 13F → 财报日历 → 生成日报），预计需要 15–40 秒…'
  :'正在执行任务，请稍候…';
 try{
  if(!panelToken){
   const st=await (await fetch('/status')).json();
   panelToken=st.token;
  }
  const timeoutMs=jobId==='run_all'?150000:90000;
  let r=await postJson('/automation/run',{job:jobId,include_ai:$('#autoIncludeAi').checked},panelToken,timeoutMs);
  if(r.error&&String(r.error).includes('刷新本地页面')){
   const st=await (await fetch('/status')).json();
   panelToken=st.token;
   r=await postJson('/automation/run',{job:jobId,include_ai:$('#autoIncludeAi').checked},panelToken,timeoutMs);
  }
  if(r.error){$('#autoMsg').textContent=r.error;return}
  if(jobId==='run_all'||jobId==='market_update')cache.clear();
  renderAutomation(r.snapshot);
  $('#autoMsg').textContent=r.entry.summary;
  if(r.entry.report){
   const btns=[...$('#autoReports').querySelectorAll('button')];
   const target=btns.find(b=>b.textContent===r.entry.report)||btns[0];
   if(target)openReport(r.entry.report,target);
  }
 }catch{
  $('#autoMsg').textContent='执行失败或超时，请确认本机服务正常运行。';
 }finally{
  btn.disabled=false;
 }
}

$('#autoBtn').onclick=()=>{autoDialog.showModal();loadAutomation()};
$('#autoClose').onclick=()=>autoDialog.close();
autoDialog.onclick=e=>{if(e.target===autoDialog)autoDialog.close()};
$('#genReportBtn').onclick=e=>triggerJob('run_all',e.currentTarget);

function fmtMb(bytes){return (bytes/(1024*1024)).toFixed(1)+' MB'}
let modelWasDownloading=false;
async function pollModelStatus(){
 const box=$('#modelBanner');
 if(!box)return;
 try{
  const r=await fetch('/model-status');
  if(!r.ok)return;
  const s=await r.json();
  if(s.state==='ready'){
   if(modelWasDownloading){
    modelWasDownloading=false;
    box.hidden=false;
    box.className='model-banner ready';
    box.replaceChildren(el('div','✓ FinBERT 情绪模型下载完成，新闻情绪分析已就绪！','model-banner-title'));
    if(tab==='sentiment-macro'){cache.delete(cacheKey());run(true)}
    setTimeout(()=>{box.hidden=true},4500);
   }else{
    box.hidden=true;
   }
   return;
  }
  if(s.state==='pending'&&panelToken){
   await postJson('/model-download',{},panelToken).catch(()=>{});
   setTimeout(pollModelStatus,800);
   return;
  }
  if(s.state==='downloading'){
   modelWasDownloading=true;
   box.hidden=false;
   box.className='model-banner';
   const top=el('div','','model-banner-top');
   const title=el('span','','model-banner-title');
   title.append('首次启动 · 正在后台下载英文情绪模型（FinBERT）');
   if(s.host)title.append(el('span','来源 '+s.host,'tag ok'));
   const statTxt=s.total>0
    ?fmtMb(s.downloaded)+' / '+fmtMb(s.total)+'（'+s.percent.toFixed(1)+'%）'
    :(s.downloaded>0?fmtMb(s.downloaded)+' · 正在下载…':'正在连接下载源…');
   top.append(title,el('span',statTxt,'model-banner-stat'));
   const bar=el('progress');
   bar.max=100;
   if(s.total>0)bar.value=s.percent;
   const sub=el('div','下载期间不影响个股研究、机构高管、宏观、回测与组合风险；下载完成后自动刷新情绪模块并永久缓存。','model-banner-sub');
   box.replaceChildren(top,bar,sub);
   setTimeout(pollModelStatus,1000);
   return;
  }
  if(s.state==='error'){
   modelWasDownloading=false;
   box.hidden=false;
   box.className='model-banner err';
   const top=el('div','','model-banner-top');
   top.append(el('span','FinBERT 情绪模型暂未下载完成','model-banner-title'),el('span','其他页面可正常使用','model-banner-stat'));
   const sub=el('div','','model-banner-sub');
   sub.append(el('span',s.error||'请检查网络后重试'));
   const retry=el('button','重试下载','ghost-btn');
   retry.type='button';
   retry.onclick=async()=>{
    if(!panelToken){
     const st=await (await fetch('/status')).json();
     panelToken=st.token;
    }
    await postJson('/model-download',{},panelToken).catch(()=>{});
    pollModelStatus();
   };
   sub.append(retry);
   box.replaceChildren(top,sub);
  }
 }catch{}
}

syncWatchlistFromServer();
controls();
pollModelStatus();
run();
