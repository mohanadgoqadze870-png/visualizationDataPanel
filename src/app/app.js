const $=s=>document.querySelector(s);
const el=(tag,text='',cls='')=>{const node=document.createElement(tag);if(text!==''&&text!=null)node.textContent=text;if(cls)node.className=cls;return node};
function link(text,url){
  const a=el('a',text);a.href=url;a.target='_blank';a.rel='noopener noreferrer';return a;
}

const valid=s=>/^[A-Z][A-Z0-9.-]{0,9}$/.test(s||'');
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

const pages=[
  ['research','01','个股研究','财报 / 行情 / 盈利预期 / 简化 DCF 估值 / 同业横评一站式'],
  ['institutional','02','机构与高管','13F 机构季度持仓分布 + Form 4 高管增减持监控'],
  ['sentiment-macro','03','情绪与宏观','FinBERT 英文新闻标题情绪 + FRED 美国宏观四指标'],
  ['backtest','04','策略回测','均线择时净值、最大回撤、交易成本敏感性与调仓明细'],
  ['portfolio','05','组合风险','多标的日收益相关性矩阵、风险平价 / HRP 与风险拆解']
];

const fields=[
  ['OLLAMA_API_KEY','AI API Key（OpenAI 兼容接口）','云端调用 AI 解读摘要（如 Ollama Cloud / 智谱 / OpenAI 等），留空则静默降级',''],
  ['OLLAMA_BASE_URL','AI Base URL（OpenAI 兼容地址）','默认 https://ollama.com/v1，可填任意兼容 /chat/completions 的云端地址',''],
  ['OLLAMA_MODEL','AI 模型名称','默认 glm-5.3-flash，需与上方接口支持的模型 ID 一致',''],
  ['FMP_API_KEY','FMP API Key','可选 · 财报扩展数据（免费层约 250 次/天）','https://site.financialmodelingprep.com/developer/docs/dashboard'],
  ['FRED_API_KEY','FRED API Key','可选 · 美国宏观利率/通胀/就业/GDP','https://fred.stlouisfed.org/docs/api/api_key.html'],
  ['SEC_USER_AGENT','SEC 联系信息','免 Key · 填英文名称与邮箱，访问 SEC 申报时发送','']
];

let token='',enabled={};
const dirDialog=$('#dirDialog');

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
 if(!q)return LOCAL_CATALOG.slice(0,limit).map(([symbol,zh,en])=>({symbol,zh,en,reason:'热门标的'}));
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

function attachSuggest(input,box,onPick){
 let items=[],active=-1,reqId=0;
 function hide(){box.hidden=true;active=-1}
 function draw(q){
  box.replaceChildren();
  const head=el('div','','suggest-head');
  head.append(el('span',q?'猜你想搜 · 代码/中英文/纠错':'热门美股速选'),el('span','↑↓ · ↵'));
  box.append(head);
  if(!items.length){
   box.append(el('div','未找到相近标的，可直接输入准确美股代码（如 NVDA）','suggest-empty'));
   box.hidden=false;
   return;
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
   items=data.items;
   active=0;
   draw(q);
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

function currentSymbol(){
  const raw=$('#symbol').value.trim().toUpperCase();
  return valid(raw)?raw:'';
}

function syncWatchState(){
  const s=currentSymbol();
  for(const b of document.querySelectorAll('#homeWatchlist button')){
    b.setAttribute('aria-pressed',String(b.dataset.symbol===s));
  }
}

function renderWatchlist(){
  const wBox=$('#homeWatchlist');
  wBox.replaceChildren(el('span','常用自选'));
  for(const s of watchlist){
    const b=el('button',s);
    b.type='button';
    b.dataset.symbol=s;
    b.onclick=()=>{
      $('#symbol').value=s;
      $('#symbol').setCustomValidity('');
      syncWatchState();
      openDirectory();
    };
    wBox.append(b);
  }
  syncWatchState();
}

function openDirectory(note=''){
  const s=currentSymbol();
  if(!s){
    $('#symbol').focus();
    $('#symbol').setCustomValidity('请输入美股代码（如 NVDA）');
    $('#symbol').reportValidity();
    return;
  }
  $('#symbol').value=s;
  syncWatchState();

  const secretKeys=['OLLAMA_API_KEY','FMP_API_KEY','FRED_API_KEY','SEC_USER_AGENT'];
  const savedCount=secretKeys.filter(k=>enabled[k]).length;
  $('#dirSymbolBadge').textContent=s;
  const kBadge=$('#dirKeyBadge');
  kBadge.textContent='已配置密钥 '+savedCount+' / '+secretKeys.length;
  kBadge.className=savedCount?'tag ok':'tag';
  $('#dirSubtitle').textContent=note||'进入任意页面后，仍可通过顶部导航栏随时一键切换其他页面（支持快捷键 1–5）';

  const list=$('#dirList');
  list.replaceChildren();
  pages.forEach(([id,idx,title,desc],i)=>{
    const a=el('a','','dir-item');
    a.href='/analysis?symbol='+encodeURIComponent(s)+'#'+id;
    const left=el('div','','dir-item-main');
    const head=el('div','','dir-item-head');
    head.append(el('span',idx,'page-idx'),el('strong',title));
    left.append(head,el('span',desc,'page-desc'));
    const right=el('span','进入 ↵','dir-go');
    right.title='按快捷键 '+(i+1);
    a.append(left,right);
    list.append(a);
  });

  if(!dirDialog.open)dirDialog.showModal();
}

async function loadStatus(){
  const res=await fetch('/status');
  const payload=await res.json();
  ({token,enabled}=payload);
  const aiCfg=payload.ai||{base_url:'https://ollama.com/v1',model:'glm-5.3-flash'};
  const secretKeys=['OLLAMA_API_KEY','FMP_API_KEY','FRED_API_KEY','SEC_USER_AGENT'];
  const savedCount=secretKeys.filter(k=>enabled[k]).length;
  const badge=$('#keySummary');
  badge.textContent='已配置 '+savedCount+' / '+secretKeys.length;
  badge.className=savedCount?'tag ok':'tag';

  $('#inputs').replaceChildren();
  for(const [key,title,desc,url] of fields){
    const div=el('div','','field'),label=el('label',title,'label'),p=el('p',desc);
    label.htmlFor=key;
    const isPlain=key==='OLLAMA_BASE_URL'||key==='OLLAMA_MODEL';
    const curVal=key==='OLLAMA_BASE_URL'?aiCfg.base_url:key==='OLLAMA_MODEL'?aiCfg.model:'';
    if(isPlain)label.append(el('span',curVal,'tag ok'));
    else label.append(el('span',enabled[key]?'已保存':'未填写',enabled[key]?'tag ok':'tag'));
    if(url)p.append(' ',link('获取 Key ↗',url));
    const input=el('input');
    input.id=key;
    input.type=(key==='SEC_USER_AGENT'||isPlain)?'text':'password';
    input.placeholder=isPlain?curVal:(enabled[key]?'留空保留原值':key==='SEC_USER_AGENT'?'Name you@example.com':'粘贴 API Key');
    input.autocomplete='off';input.maxLength=512;input.spellcheck=false;
    div.append(label,p,input);
    if(!isPlain&&enabled[key]){
      const clear=el('label','','foot clear-row'),check=el('input');
      check.type='checkbox';check.id='clear_'+key;
      clear.append(check,' 保存时清除此项');
      div.append(clear);
    }
    $('#inputs').append(div);
  }
}

$('#credentials').onsubmit=async e=>{
  e.preventDefault();
  const set={},clear=[],btn=e.target.querySelector('button[type=submit]');
  for(const [key] of fields){
    const v=$('#'+key).value.trim();
    if(v)set[key]=v;
    if($('#clear_'+key)?.checked)clear.push(key);
  }
  btn.disabled=true;
  try{
    const r=await (await fetch('/settings',{
      method:'POST',
      headers:{'Content-Type':'application/json','X-Panel':token},
      body:JSON.stringify({set,clear})
    })).json();
    if(r.error){$('#message').textContent=r.error;return}
    e.target.reset();
    await loadStatus();
    $('#message').textContent='密钥已保存到本机 .env。';
    openDirectory('密钥已保存，请选择要进入的投研页面（进入后顶部仍可随时快速切换）：');
  }catch{
    $('#message').textContent='保存未确认，请检查本机服务后刷新页面。';
  }finally{
    btn.disabled=false;
  }
};

const suggest=attachSuggest($('#symbol'),$('#symbolSuggest'),sym=>{
 $('#symbol').value=sym;
 $('#symbol').setCustomValidity('');
 syncWatchState();
 openDirectory();
});

$('#symbol').oninput=e=>{e.target.setCustomValidity('');syncWatchState()};
$('#lookup').onsubmit=e=>{
 e.preventDefault();
 const resolved=suggest.resolve($('#symbol').value);
 if(!resolved){
  if($('#symbolSuggest').hidden){
   $('#symbol').setCustomValidity('请输入美股代码或中英文名称（如 NVDA / 英伟达）');
   $('#symbol').reportValidity();
  }
  return;
 }
 $('#symbol').value=resolved;
 suggest.hide();
 openDirectory();
};
$('#dirClose').onclick=()=>dirDialog.close();
dirDialog.onclick=e=>{if(e.target===dirDialog)dirDialog.close()};
window.addEventListener('keydown',e=>{
  if(!dirDialog.open)return;
  const idx=Number(e.key)-1;
  if(idx>=0&&idx<pages.length){
    const s=currentSymbol()||'NVDA';
    location.href='/analysis?symbol='+encodeURIComponent(s)+'#'+pages[idx][0];
  }
});

function fmtMb(bytes){
  return (bytes/(1024*1024)).toFixed(1)+' MB';
}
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
        box.replaceChildren(el('div','✓ FinBERT 情绪模型下载完成，所有页面已完全就绪！','model-banner-title'));
        setTimeout(()=>{box.hidden=true},4500);
      }else{
        box.hidden=true;
      }
      return;
    }
    if(s.state==='pending'&&token){
      await fetch('/model-download',{method:'POST',headers:{'Content-Type':'application/json','X-Panel':token},body:'{}'}).catch(()=>{});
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
      const sub=el('div','下载期间不影响其他功能（行情、估值、同业、宏观、回测、组合均可正常使用），下载完自动永久缓存。','model-banner-sub');
      box.replaceChildren(top,bar,sub);
      setTimeout(pollModelStatus,1000);
      return;
    }
    if(s.state==='error'){
      modelWasDownloading=false;
      box.hidden=false;
      box.className='model-banner err';
      const top=el('div','','model-banner-top');
      top.append(el('span','FinBERT 情绪模型暂未下载完成','model-banner-title'),el('span','不影响其他页面使用','model-banner-stat'));
      const sub=el('div','','model-banner-sub');
      sub.append(el('span',s.error||'请检查网络后重试'));
      const retry=el('button','重试下载');
      retry.type='button';
      retry.onclick=async()=>{
        if(!token)return;
        await fetch('/model-download',{method:'POST',headers:{'Content-Type':'application/json','X-Panel':token},body:'{}'}).catch(()=>{});
        pollModelStatus();
      };
      sub.append(retry);
      box.replaceChildren(top,sub);
    }
  }catch{}
}

const initialSymbol=new URLSearchParams(location.search).get('symbol');
if(valid(initialSymbol))$('#symbol').value=initialSymbol;
renderWatchlist();
loadStatus().then(()=>pollModelStatus()).catch(()=>{
  $('#keySummary').textContent='未连接';
  $('#message').textContent='无法连接本机服务，请确认启动脚本正在运行。';
});
