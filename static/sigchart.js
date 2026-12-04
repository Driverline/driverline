/* sigchart-v1: the picture behind a signal. window.sigChart(data) returns a DOM element; data comes from /api/signals/{id}/chart.
   Drawn like the Analysis chart: candles, the lines the setup is based on, the signal candle, and entry / stop / target as a zone. */
(function(){
function esc(s){return String(s).replace(/[&<>"]/g,function(m){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m]})}
function fmt(x){x=Number(x);var d=Math.abs(x)>=1000?2:Math.abs(x)>=50?3:Math.abs(x)>=1?4:5;return x.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d})}
var COL={entry:'#ffd166',sl:'#ff7b7b',tp:'#46d6a4',ceiling:'#ffb454',floor:'#5cc8ff',ema:'#b49cff',ema2:'#5cc8ff',band:'#7d8bb3'};
function svg(v){
  var W=340,H=270,L=6,R=84,T=14,B=14,pw=W-L-R,ph=H-T-B,cs=v.candles,n=cs.length,o=[];
  var lo=Math.min.apply(null,cs.map(function(c){return c[3]})),hi=Math.max.apply(null,cs.map(function(c){return c[2]}));
  v.levels.forEach(function(l){lo=Math.min(lo,l.price);hi=Math.max(hi,l.price)});
  var pad=(hi-lo)*0.06||1;lo-=pad;hi+=pad;
  var y=function(p){return T+ph*(1-(p-lo)/(hi-lo))},step=pw/(n+6),bw=Math.max(1.6,step*0.62),x=function(i){return L+step*(i+0.5)};
  var lv={};v.levels.forEach(function(l){lv[l.kind]=l.price});
  var aria='Chart of '+n+' '+v.tf_label+' candles for a '+v.direction+' setup. Entry '+fmt(lv.entry)+', stop '+fmt(lv.sl)+', target '+fmt(lv.tp)+'. Price now '+fmt(v.price)+'.';
  o.push('<svg viewBox="0 0 '+W+' '+H+'" width="100%" role="img" aria-label="'+esc(aria)+'" style="display:block;max-width:100%;height:auto;font-family:inherit">');
  o.push('<rect x="0" y="0" width="'+W+'" height="'+H+'" rx="10" fill="#07102a" stroke="#16305f"/>');
  /* the trade: green zone entry to target, red zone entry to stop, from the signal candle to the right edge */
  var x0=x(v.marker)-step/2,zw=L+pw-x0;
  o.push('<rect x="'+x0+'" y="'+Math.min(y(lv.entry),y(lv.tp))+'" width="'+zw+'" height="'+Math.abs(y(lv.tp)-y(lv.entry))+'" fill="rgba(70,214,164,.13)"/>');
  o.push('<rect x="'+x0+'" y="'+Math.min(y(lv.entry),y(lv.sl))+'" width="'+zw+'" height="'+Math.abs(y(lv.sl)-y(lv.entry))+'" fill="rgba(255,123,123,.13)"/>');
  /* lines the setup is based on */
  v.lines.forEach(function(ln){var d=[];ln.vals.forEach(function(p,i){if(p!==null)d.push((d.length?'L':'M')+x(i).toFixed(1)+' '+y(p).toFixed(1))});
    if(d.length)o.push('<path d="'+d.join(' ')+'" fill="none" stroke="'+(COL[ln.kind]||'#ccc')+'" stroke-width="1.3"'+(ln.kind==='band'?' stroke-dasharray="3 3" stroke-opacity=".8"':'')+'/>')});
  cs.forEach(function(c,i){var up=c[4]>=c[1],k=up?'#46d6a4':'#ff7b7b',xx=x(i),t=y(Math.max(c[1],c[4])),b=y(Math.min(c[1],c[4]));
    o.push('<line x1="'+xx+'" x2="'+xx+'" y1="'+y(c[2])+'" y2="'+y(c[3])+'" stroke="'+k+'" stroke-width="1"/>');
    o.push('<rect x="'+(xx-bw/2)+'" y="'+t+'" width="'+bw+'" height="'+Math.max(1,b-t)+'" fill="'+(up?'#07102a':k)+'" stroke="'+k+'" stroke-width="1"/>')});
  /* the signal candle */
  var m=cs[v.marker],buy=v.direction==='BUY',mx=x(v.marker),my=buy?y(m[3])+9:y(m[2])-9;
  o.push('<circle cx="'+mx+'" cy="'+(buy?y(m[3])+8:y(m[2])-8)+'" r="6" fill="#ffd166"/>');
  o.push('<text x="'+mx+'" y="'+(buy?y(m[3])+11.2:y(m[2])-4.8)+'" text-anchor="middle" font-size="9" font-weight="700" fill="#07102a">'+(buy?'▲':'▼')+'</text>');
  /* labelled levels on the right */
  var labs=[];
  v.levels.forEach(function(l){var yy=y(l.price),k=COL[l.kind]||'#ccc',solid=l.kind==='entry'||l.kind==='sl'||l.kind==='tp';
    o.push('<line x1="'+(solid?x0:L)+'" x2="'+(L+pw)+'" y1="'+yy+'" y2="'+yy+'" stroke="'+k+'" stroke-width="'+(solid?1.6:1.2)+'"'+(solid?'':' stroke-dasharray="5 3"')+'/>');
    labs.push({y:yy,k:k,a:l.label,b:fmt(l.price)})});
  var py=y(v.price);o.push('<line x1="'+L+'" x2="'+(L+pw)+'" y1="'+py+'" y2="'+py+'" stroke="#fff" stroke-opacity=".5" stroke-width="1"/>');
  o.push('<circle cx="'+x(n-1)+'" cy="'+py+'" r="3.2" fill="#fff"/>');
  labs.push({y:py,k:'#ffffff',a:'Price now',b:fmt(v.price)});
  labs.sort(function(p,q){return p.y-q.y});
  for(var i=1;i<labs.length;i++)if(labs[i].y-labs[i-1].y<25)labs[i].y=labs[i-1].y+25;
  var over=labs.length?labs[labs.length-1].y+12-(H-4):0;if(over>0)for(var j=labs.length-1;j>=0;j--){labs[j].y-=over;if(j&&labs[j].y-labs[j-1].y<25)labs[j-1].y=labs[j].y-25}
  labs.forEach(function(l){o.push('<text x="'+(L+pw+5)+'" y="'+(l.y-1)+'" fill="'+l.k+'" font-size="9.5" font-weight="700">'+esc(l.a)+'</text><text x="'+(L+pw+5)+'" y="'+(l.y+10)+'" fill="#cfd9f6" font-size="9.5">'+esc(l.b)+'</text>')});
  o.push('</svg>');return o.join('')
}
function mk(t,c,x){var e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e}
window.sigChart=function(v){
  var box=mk('div','sigchart');
  if(!v||!v.available){var m=mk('div','mut',(v&&v.message)||'The chart is not available right now.');box.append(m);return box}
  var meta=mk('div','mut',v.setup+' · '+v.tf_label+' candles');meta.style.marginBottom='6px';box.append(meta);
  if(v.chips&&v.chips.length){var r=mk('div');r.style.cssText='display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px';
    v.chips.forEach(function(c){var s=mk('span','',c.label+' trend · '+(c.dir==='up'?'Up':'Down'));
      s.style.cssText='padding:4px 10px;border-radius:999px;border:1px solid '+(c.dir==='up'?'#46d6a4':'#ff7b7b')+';font-size:13px';r.append(s)});box.append(r)}
  var holder=mk('div');holder.innerHTML=svg(v);box.append(holder);
  var key=mk('div','mut');key.style.cssText='margin-top:6px;font-size:13px';
  key.textContent='The yellow marker is the candle that created the signal. Green area: from entry to target. Red area: from entry to stop.'+(v.lines.length?' The '+(v.lines[0].kind==='band'?'dashed lines are the bands':'purple and blue lines are the averages')+' the setup is based on.':'');
  box.append(key);
  v.story.forEach(function(s){var r=mk('div'),b=mk('span','',s.kind==='buy'?'PRICE DID':s.kind==='sell'?'PRICE DID':s.kind==='wait'?'WHY':'THE TRADE');
    var kc=s.kind==='buy'?'#46d6a4':s.kind==='sell'?'#ff7b7b':s.kind==='stop'?'#ffd166':'#9fb0d9';
    r.style.cssText='display:flex;gap:10px;align-items:flex-start;margin:8px 0;padding:8px 10px;border-radius:10px;border:1px solid #16305f;border-left:4px solid '+kc;
    b.style.cssText='font-size:11px;font-weight:700;letter-spacing:.06em;color:'+kc+';min-width:62px;padding-top:2px';
    r.append(b,mk('span','',s.text));box.append(r)});
  var n=mk('div','mut',v.note);n.style.cssText='margin-top:8px;font-size:12px';box.append(n);
  return box
};
/* The chart as a panel: a Hide / Show button (the choice is remembered while the page is open), the time left to enter, and the picture.
   The picture is kept in memory, so the Signals page rebuilding its list every minute repaints it at once instead of flashing it away. */
var CACHE={},OPEN={};
function leftText(exp){var m=Math.ceil((exp-Date.now()/1000)/60);return m>1?'Valid for about '+m+' more minutes':m>0?'Valid for about 1 more minute':'No longer fresh enough to enter'}
window.sigChartPanel=function(id,url,getJson,expires){
  var w=mk('div','sigpanel');w.style.cssText='margin-top:12px;border-top:1px solid #16305f;padding-top:10px';
  var bar=mk('div');bar.style.cssText='display:flex;align-items:center;justify-content:space-between;gap:10px';
  var ttl=mk('div','','What this signal is saying');ttl.style.fontWeight='700';
  var btn=mk('button','ghost');btn.style.cssText='width:auto;padding:6px 12px;font-size:14px;margin:0';
  bar.append(ttl,btn);w.append(bar);
  var val=null;
  if(expires){val=mk('div','mut');val.style.cssText='margin-top:6px;font-size:13px';w.append(val)}
  var body=mk('div');w.append(body);
  function tick(){if(val)val.textContent=leftText(expires)+'. Take your time with the chart, then decide.'}
  if(val){tick();var iv=setInterval(function(){if(!document.body.contains(w)){clearInterval(iv);return}tick()},20000)}
  function paint(v){body.textContent='';body.append(window.sigChart(v))}
  function load(){
    var hit=CACHE[id];
    if(hit){paint(hit.v)}else{body.textContent='Loading chart...';body.className='mut'}
    if(hit&&Date.now()-hit.t<180000)return;                        /* fresh enough: no request */
    getJson(url).then(function(v){CACHE[id]={t:Date.now(),v:v};body.className='';paint(v)},
      function(){if(!hit){body.className='';paint({available:false,message:'The chart could not be loaded. The levels above are still correct.'})}});
  }
  function sync(){var o=OPEN[id]!==false;btn.textContent=o?'Hide chart':'Show chart';body.hidden=!o;if(o)load()}
  btn.onclick=function(){OPEN[id]=OPEN[id]===false;sync()};
  sync();return w
};
})();
