(()=>{
'use strict';
const root = document.getElementById('retail');
if (!root) return;
const $ = s=>root.querySelector(s);
const iso = date=> date.toISOString().slice(0,10);
const add = (day,n)=>{const d=new Date(day+'T12:00:00Z');d.setUTCDate(d.getUTCDate()+n);return iso(d)};
let today = new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Istanbul',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
const fmt = day=>day ? new Intl.DateTimeFormat('tr-TR',{day:'numeric',month:'short',timeZone:'UTC'}).format(new Date(day+'T12:00:00Z')):'—';
const money = n=>new Intl.NumberFormat('tr-TR',{style:'currency',currency:'TRY'}).format(n||0);
const safe = s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let pieces = [];
const pieceName = id=>{const p=pieces.find(x=>x.id===id);return p?p.model+(p.size?' · '+p.size+' beden':''):'Özel dikim'};
const names={reserved:'Ayrıldı',fitting:'Prova',alteration:'Tadilatta',ready:'Teslime hazır',delivered:'Teslim edildi',out:'Kirada',cleaning:'Temizlikte',closed:'İade tamamlandı',cancelled:'İptal'};
const steps={sale:{reserved:['fitting','alteration','ready'],fitting:['alteration','ready'],alteration:['ready'],ready:['delivered']},rent:{reserved:['fitting','alteration','out'],fitting:['alteration','out'],alteration:['out'],out:['cleaning'],cleaning:['closed']}};
const openParams=new URLSearchParams(window.location.search);
let calendarScope=openParams.has('urun')?'tag:'+openParams.get('urun'):openParams.has('model')?'model:'+openParams.get('model'):'';
let rows=[],tab=calendarScope?'calendar':'all' ,quick='',date=today,detailId='',mode='sale',loaded=false,busy=false;
function applyData(payload){
  const isToday = date===today;
  today = payload.today;
  if(isToday) date=today;
  pieces=payload.pieces; rows=payload.rows;loaded=true;
}
async function request(payload){
  const req = payload ? {method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':$('#entry input[name="csrfmiddlewaretoken"]').value},body:JSON.stringify(payload)} : {cache:'no-store',credentials:'same-origin'};
  const res=await fetch(payload?window.location.pathname:window.location.pathname+'?data=1',req);
  const body=await res.json().catch(()=>({}));
  if(!res.ok||!Array.isArray(body.rows))throw Error(body.error||'Bağlantı kurulamadı. Sayfayı yenileyip tekrar deneyin.');
  applyData(body);
}
let retryKey=null;
async function save(payload,onSuccess,onError){
  if(busy)return;
  busy=true;
  const signature=JSON.stringify(payload);
  if(retryKey?.signature!==signature)retryKey={signature,key:crypto.randomUUID()};
  try{await request({...payload,requestKey:retryKey.key});retryKey=null;onSuccess()}
  catch(e){onError(e.message)}
  finally{busy=false}
}
async function load(){
  try{await request();render()}catch{$('#pane').textContent='Kayıtlar yüklenemedi. Sayfayı yenileyin.'}
}
function toast(s){$('#toast').textContent=s;clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('#toast').textContent='',2400)}
const closed=r=>['delivered','closed','cancelled'].includes(r.status);
const overdue=r=>r.type==='rent'&&r.status==='out'&&r.end<today;
const stats={fitting:r=>r.fitting===today&&!closed(r)&&!['out','cleaning'].includes(r.status),delivery:r=>r.start===today&&!closed(r)&&!['out','cleaning'].includes(r.status),late:overdue};
const quickLabel={fitting:'Bugünkü provalar',delivery:'Bugünkü teslimler',late:'Geciken iadeler'};
function endBlock(r){
  if(r.type==='sale')return '9999-12-31';
  if(r.status==='closed')return r.readyOn?add(r.readyOn,-1):add(r.end,1);
  if(r.status==='cleaning'||overdue(r))return '9999-12-31';
  return add(r.end,1);
}
function startBlock(r){return r.type==='sale'?(r.stockFrom||r.start):r.start}
function blocked(id,from,to){return rows.find(r=>r.piece===id&&r.status!=='cancelled'&&startBlock(r)<=to&&endBlock(r)>=from&&!(r.status==='closed'&&endBlock(r)<today&&from>=today))}
function clothing(r){return r.piece?pieceName(r.piece):r.model||'Özel dikim'}
function pill(r){const danger=overdue(r);return '<span class="tag '+(danger?'danger':closed(r)?'ok':r.type==='rent'?'blue':'')+'">'+(danger?'İade gecikti':names[r.status])+'</span>'}
function render(){
  for(const x in stats){$('#'+x+'-count').textContent=rows.filter(stats[x]).length;const b=$('[data-quick="'+x+'"]');b.classList.toggle('chosen',quick===x);b.setAttribute('aria-pressed',String(quick===x))}
  root.querySelectorAll('[data-tab]').forEach(b=>{b.classList.toggle('active',b.dataset.tab===tab);b.setAttribute('aria-pressed',String(b.dataset.tab===tab))});
  if(!loaded)return;
  if(tab==='calendar'){calendar();return}
  const list=rows.filter(r=>(tab==='all'||r.type===tab)&&(!quick||stats[quick](r))).sort((a,b)=>a.start.localeCompare(b.start)||a.id.localeCompare(b.id));
  $('#pane').innerHTML='<div class="tools"><h2>'+safe(quickLabel[quick]||({all:'Mağaza işleri',sale:'Perakende satışlar',rent:'Kiralama kayıtları'}[tab]))+'</h2><span class="hint">'+list.length+' kayıt</span></div>'+
  (list.length?'<div class="scroll"><table class="records"><thead><tr><th>Müşteri</th><th>Gelinlik</th><th>Teslim / İade</th><th>Durum</th><th>Kalan</th><th></th></tr></thead><tbody>'+
  list.map(r=>'<tr><td><strong>'+safe(r.customer)+'</strong><small>'+safe(r.id)+' · '+(r.type==='sale'?'Satış':'Kiralama')+'</small></td><td>'+safe(clothing(r))+(r.piece?'<small><button type="button" class="calendar-code" data-piece="'+safe(r.piece)+'">'+safe(r.piece)+'</button></small>':'')+'</td><td>'+fmt(r.start)+(r.end?'<small>İade '+fmt(r.end)+'</small>':'')+'</td><td>'+pill(r)+'</td><td class="money">'+money(Math.max(0,r.total-r.paid))+'</td><td><button class="btn" data-detail="'+safe(r.id)+'">Detay</button></td></tr>').join('')+'</tbody></table></div>':'<div class="empty">Bu görünümde kayıt yok.</div>');
}
const monthFmt = new Intl.DateTimeFormat('tr-TR',{month:'long',year:'numeric',timeZone:'UTC'});
const dayFmt = new Intl.DateTimeFormat('tr-TR',{day:'numeric',month:'long',weekday:'long',timeZone:'UTC'});
const dateUTC = day=>new Date(day+'T12:00:00Z');
const monthStart = day=>day.slice(0,7)+'-01';
function shiftMonth(day,n){
  const d=dateUTC(monthStart(day));d.setUTCMonth(d.getUTCMonth()+n);
  return d.getUTCFullYear()>=1&&d.getUTCFullYear()<=9998?iso(d):null;
}
function calendarTracks(records,first,last,showAvailability){
  const events=[];
  function push(r,from,to,type,label,when){
    if(!from||!to||to<from||from>last||to<first)return;
    const low=from<first?first:from, high=to>last?last:to;
    events.push({r,from:low,to:high,type,label,when});
  }
  for(const r of records){
    if(r.status==='cancelled')continue;
    if(r.type==='rent'){
      const usedUntil=r.returnedOn?r.returnedOn:r.end;
      push(r,r.start,usedUntil,rentStyle(r),'Kiralama','Teslim '+fmt(r.start)+' · İade '+fmt(r.end));
      if(r.returnedOn&&r.returnedOn!==r.end&&r.end>=r.start){
        push(r,r.returnedOn,r.returnedOn,'return','İade alındı',fmt(r.returnedOn));
      }
      const prepFrom=r.returnedOn||add(r.end,1);
      if(showAvailability){
        push(r,prepFrom,endBlock(r),overdue(r)?'late':'clean',
          r.status==='cleaning'?'Temizlikte':overdue(r)?'İade gecikti':'Hazırlık','');
      }else if(r.status==='cleaning'&&r.returnedOn){
        push(r,r.returnedOn,r.returnedOn,'clean','Temizlikte','');
      }else if(overdue(r)){
        push(r,today,today,'late','İade gecikti','');
      }
      if(r.status==='closed'&&r.readyOn)push(r,r.readyOn,r.readyOn,'clean','Temizlik tamam','');
    }else{
      push(r,r.start,r.start,'sale','Satış teslimi',fmt(r.start));
    }
    if(r.fitting)push(r,r.fitting,r.fitting,'fitting','Prova',fmt(r.fitting));
  }
  return events.sort((a,b)=>a.from.localeCompare(b.from)||a.to.localeCompare(b.to));
}
function rentStyle(r){return overdue(r)?'late':'rent'}
function qrLink(tag){return '<a class="btn retail-qr" href="?qr='+encodeURIComponent(tag)+'" target="_blank" rel="noopener">QR etiketi</a>'}
function changeCalendarScope(next){
  calendarScope=next;
  const url=new URL(window.location.href);
  url.searchParams.delete('urun');url.searchParams.delete('model');
  if(next.startsWith('tag:'))url.searchParams.set('urun',next.slice(4));
  if(next.startsWith('model:'))url.searchParams.set('model',next.slice(6));
  window.history.replaceState(null,'',url);
  tab='calendar';quick='';render();
}
function calendar(){
  const month=monthStart(date), next=shiftMonth(date,1);
  const monthEnd=next?add(next,-1):'9998-12-31';
  const first=add(month,-((dateUTC(month).getUTCDay()+6)%7));
  const last=add(monthEnd,(7-dateUTC(monthEnd).getUTCDay())%7);
  const exact=calendarScope.startsWith('tag:')?calendarScope.slice(4):'';
  const model=calendarScope.startsWith('model:')?calendarScope.slice(6):'';
  const shown=pieces.filter(p=>(!exact||p.id===exact)&&(!model||p.model===model));
  const shownIds=new Set(shown.map(p=>p.id));
  const models=[...new Set(pieces.map(p=>p.model))];
  const records=calendarScope?rows.filter(r=>shownIds.has(r.piece)):rows;
  const events=calendarTracks(records,first,last,Boolean(calendarScope));
  const byDay=new Map();
  for(const e of events)for(let day=e.from;day<=e.to;day=add(day,1)){
    if(!byDay.has(day))byDay.set(day,[]);
    byDay.get(day).push(e);
  }
  const displayRank={sale:0,return:0,fitting:1,rent:2,late:2,clean:3};
  for(const entries of byDay.values()) entries.sort((a,b)=>displayRank[a.type]-displayRank[b.type]);
  const option=(value,label)=>'<option value="'+safe(value)+'"'+(calendarScope===value?' selected':'')+'>'+safe(label)+'</option>';
  const dayNames=['Pazartesi','Salı','Çarşamba','Perşembe','Cuma','Cumartesi','Pazar'];
  const shortNames=['Pzt','Sal','Çar','Per','Cum','Cmt','Paz'];
  function eventTitle(x){return x.r.customer+' · '+clothing(x.r)+' · '+x.label+(x.when?' · '+x.when:'')}
  function dayLabel(x,d){
    if(x.type==='rent'||x.type==='late'&&x.label==='Kiralama'){
      if(d===x.r.start&&d===(x.r.returnedOn||x.r.end))return 'Teslim ve iade';
      if(d===x.r.returnedOn)return 'İade alındı';
      if(d===x.r.start)return 'Teslim';
      if(d===x.r.end)return 'Planlanan iade';
    }
    return x.label;
  }
  function dayCell(d){
    const entries=byDay.get(d)||[];
    const inMonth=d.startsWith(month.slice(0,7));
    const title=dayFmt.format(dateUTC(d));
    const classes=[inMonth?'':'outside',d===date?'chosen-day':'',d===today?'today':''].filter(Boolean).join(' ');
    return '<td class="'+classes+'" data-calendar-date="'+d+'"><button type="button" class="day-select" data-day="'+d+'" aria-pressed="'+(d===date)+'"'+(d===today?' aria-current="date"':'')+' aria-label="'+safe(title+(entries.length?' · '+entries.length+' kayıt':''))+'"><time datetime="'+d+'">'+Number(d.slice(-2))+'</time></button>'+
      '<div class="day-dots" aria-hidden="true">'+entries.slice(0,3).map(x=>'<i class="'+x.type+'"></i>').join('')+'</div>'+
      '<div class="day-items">'+entries.slice(0,2).map(x=>'<button type="button" class="day-event '+x.type+'" data-detail="'+safe(x.r.id)+'" title="'+safe(eventTitle(x))+'" aria-label="'+safe(eventTitle(x))+'"><strong>'+safe(x.r.customer)+'</strong><small>'+safe(dayLabel(x,d))+'</small></button>').join('')+
      (entries.length>2?'<button type="button" class="day-more" data-day="'+d+'">+'+(entries.length-2)+' kayıt</button>':'')+'</div></td>';
  }
  let body='';
  for(let week=first;week<=last;week=add(week,7)){
    body+='<tr>'+Array.from({length:7},(_,i)=>dayCell(add(week,i))).join('')+'</tr>';
  }
  const picked=byDay.get(date)||[];
  const availability=exact&&shown.length&&!picked.length
    ? (blocked(exact,date,date)?'Bu gün müsait değil.':'Bu gün müsait.'):'Bu güne ait kayıt yok.';
  $('#pane').innerHTML='<div class="tools"><h2>'+safe(exact?'Ürün takvimi':model?'Model takvimi':'Genel takvim')+'</h2></div>'+
  '<div class="chooser calendar-tools"><label>Ürün kodu / model<select id="calendar-product">'+option('','Tüm ürünler')+
  '<optgroup label="Ürün kodları">'+pieces.map(p=>option('tag:'+p.id,p.id+' · '+pieceName(p.id))).join('')+'</optgroup>'+
  '<optgroup label="Modeller">'+models.map(m=>option('model:'+m,m)).join('')+'</optgroup></select></label>'+
  (exact&&shown.length?qrLink(exact):'')+'</div>'+
  '<div class="calendar-body">'+
  '<div class="month-nav"><strong id="retail-month">'+monthFmt.format(dateUTC(month))+'</strong><div class="actions">'+
  '<button type="button" class="btn" data-month="-1" aria-label="Önceki ay"'+(!shiftMonth(date,-1)?' disabled':'')+'>‹</button><button type="button" class="btn" data-today>Bugün</button>'+
  '<button type="button" class="btn" data-month="1" aria-label="Sonraki ay"'+(!next?' disabled':'')+'>›</button></div></div>'+
  '<table class="month-grid" aria-labelledby="retail-month"><thead><tr>'+dayNames.map((d,i)=>'<th scope="col" aria-label="'+d+'"><span class="full-day">'+d+'</span><span class="short-day">'+shortNames[i]+'</span></th>').join('')+
  '</tr></thead><tbody>'+body+'</tbody></table>'+
  '<section class="selected-calendar-day"><h3>'+dayFmt.format(dateUTC(date))+'</h3>'+
  (picked.length?'<ul>'+picked.map(x=>'<li><button type="button" class="calendar-agenda-row" data-detail="'+safe(x.r.id)+'"><span class="agenda-dot '+x.type+'" aria-hidden="true"></span>'+
     '<span><strong>'+safe(x.r.customer)+'</strong><small>'+safe(clothing(x.r))+(x.r.piece?' · '+safe(x.r.piece):'')+'</small></span>'+
     '<span class="agenda-state"><strong>'+safe(dayLabel(x,date))+'</strong>'+(x.when?'<small>'+safe(x.when)+'</small>':'')+'</span></button></li>').join('')+'</ul>':
     '<p>'+safe(calendarScope&&!shown.length?'Ürün bulunamadı.':availability)+'</p>')+
  '</section></div>';
}
const form=$('#entry');
const dressForm=$('#dress-entry');
function editor(kind){
  if(!loaded)return;
  mode=kind;form.reset();
  form.elements.piece.innerHTML='<option value="">Seçin</option>'+pieces.map(p=>'<option value="'+safe(p.id)+'">'+safe(p.id)+' · '+safe(p.model)+(p.size?' · '+safe(p.size)+' beden':'')+'</option>').join('');form.elements.start.value=tab==='calendar'?date:today;form.elements.end.value=add(form.elements.start.value,2);$('#form-error').hidden=true;
  $('#editor-title').textContent=mode==='rent'?'Yeni kiralama':'Yeni satış';root.querySelectorAll('[data-rent]').forEach(el=>el.hidden=mode!=='rent');form.elements.end.required=mode==='rent';$('#mode-label').hidden=mode==='rent';syncMode();$('#editor').showModal();
}
function syncMode(){const custom=mode==='sale'&&form.elements.saleMode.value==='custom';$('#piece-label').hidden=custom;$('#model-label').hidden=!custom;form.elements.piece.required=!custom;form.elements.model.required=custom}
form.elements.saleMode.addEventListener('change',syncMode);
function fail(msg){$('#form-error').textContent=msg;$('#form-error').hidden=false}
form.addEventListener('submit',e=>{
  e.preventDefault();
  const x=Object.fromEntries(new FormData(form));
  const custom=mode==='sale'&&x.saleMode==='custom';
  save({action:'entry',kind:mode,customer:x.customer,piece:custom?'':x.piece,model:custom?x.model:'',
        fitting:x.fitting,start:x.start,end:mode==='rent'?x.end:'',total:x.total,paid:x.paid,deposit:mode==='rent'?x.deposit:'',note:x.note},
       ()=>{$('#editor').close();tab=mode;quick='';render();toast('Kayıt eklendi.')},fail);
});
dressForm.addEventListener('submit',e=>{
  e.preventDefault();
  save({action:'dress',...Object.fromEntries(new FormData(dressForm))},
       ()=>{$('#dress-editor').close();render();toast('Gelinlik eklendi.')},
       msg=>{const error=$('#dress-error');error.textContent=msg;error.hidden=false});
});
function detail(id){
  const r=rows.find(v=>v.id===id);if(!r)return;detailId=id;
  const pair=(k,v)=>'<div><small>'+k+'</small><strong>'+v+'</strong></div>';
  const upcoming=steps[r.type][r.status]||[];
  const actionNames={fitting:'Provaya al',alteration:'Tadilata al',ready:'Teslime hazır',delivered:'Teslim et',out:'Teslim et',cleaning:'İadeyi al',closed:'Temizlik tamam'};
  $('#detail-body').innerHTML='<div class="dialog-head"><h2 id="retail-detail-title">'+safe(r.customer)+'</h2><button type="button" class="close" data-close="detail" aria-label="Kapat">×</button></div><div class="detailgrid">'+pair('Durum',pill(r))+pair('Gelinlik',safe(clothing(r))+(r.piece?' · '+safe(r.piece):''))+pair('Prova',fmt(r.fitting))+pair('Teslim',fmt(r.start))+(r.end?pair('Planlanan iade',fmt(r.end)):'')+(r.returnedOn?pair('İade alındı',fmt(r.returnedOn)):'')+pair('Toplam',money(r.total))+pair('Ödenen',money(r.paid))+pair('Kalan',money(r.total-r.paid))+(r.type==='rent'?pair('İade depozitosu',money(r.deposit)+(r.depositRefunded?' · İade edildi':'')):'')+(r.note?pair('Not',safe(r.note)):'')+'</div>'+
   (r.total>r.paid&&r.status!=='cancelled'?'<div class="chooser"><label>Tahsilat (TL)<input id="payment" type="number" min="0.01" step="0.01" max="'+(r.total-r.paid).toFixed(2)+'"></label><button class="btn" data-record-payment>Ödeme ekle</button></div>':'')+
   '<p id="detail-error" class="error" role="alert" hidden></p><div class="dialog-foot actions">'+(r.type==='rent'&&r.returnedOn&&r.deposit>0&&!r.depositRefunded?'<button class="btn" data-refund>Depozitoyu iade et</button>':'')+upcoming.map(s=>'<button class="btn primary" data-status="'+s+'">'+actionNames[s]+'</button>').join('')+'</div>';
  if(!$('#detail').open)$('#detail').showModal();
}
function revise(payload){const id=detailId;save(payload,()=>{render();if($('#detail').open)detail(id);toast('Kayıt güncellendi.')},detailError)}
function detailError(msg){$('#detail-error').hidden=false;$('#detail-error').textContent=msg}
root.addEventListener('click',e=>{
  const b=e.target.closest('button');
  if(!b){
    const cell=e.target.closest('[data-calendar-date]');
    if(cell)cell.querySelector('.day-select')?.click();
    return;
  }
  const v=b.dataset;
  if(v.new)editor(v.new);
  if('dress' in v&&loaded){dressForm.reset();$('#dress-error').hidden=true;$('#dress-editor').showModal()}
  if(v.close)document.getElementById(v.close).close();
  if(v.tab==='calendar')changeCalendarScope('');
  else if(v.tab){tab=v.tab;quick='';render()}
  if(v.piece)changeCalendarScope('tag:'+v.piece);
  if(v.quick){tab='all';quick=quick===v.quick?'':v.quick;render()}
  if(v.detail)detail(v.detail);
  if(v.month){const next=shiftMonth(date,Number(v.month));if(next){date=next;calendar();$('[data-month="'+v.month+'"]')?.focus()}}
  if('today' in v){date=today;calendar();$('[data-today]')?.focus()}
  if(v.day&&v.day>='0001-01-01'&&v.day<='9998-12-31'){date=v.day;calendar();$('[data-day="'+v.day+'"]')?.focus()}
  const r=rows.find(x=>x.id===detailId);
  if(r&&v.status&&(steps[r.type][r.status]||[]).includes(v.status)){
    if(v.status==='out'&&today<r.start)return detailError('Planlanan teslim tarihi henüz gelmedi.');
    revise({action:'status',pk:r.pk,status:v.status});
  }
  if(r&&'refund' in v&&r.returnedOn&&!r.depositRefunded)revise({action:'refund',pk:r.pk});
  if(r&&'recordPayment' in v){const i=$('#payment');const n=Number(i.value);if(!i.checkValidity()||n<=0)return detailError('Kalan tutarı aşmayan, geçerli bir ödeme girin.');revise({action:'payment',pk:r.pk,amount:i.value})}
});
root.addEventListener('change',e=>{if(e.target.id==='calendar-product'){changeCalendarScope(e.target.value);$('#calendar-product').focus()}});
load();
})();
