(()=>{
'use strict';
const root = document.getElementById('retail');
if (!root) return;
const $ = s=>root.querySelector(s);
const iso = date=> date.toISOString().slice(0,10);
const add = (day,n)=>{const d=new Date(day+'T12:00:00Z');d.setUTCDate(d.getUTCDate()+n);return iso(d)};
const today = new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Istanbul',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
const fmt = day=>day ? new Intl.DateTimeFormat('tr-TR',{day:'numeric',month:'short',timeZone:'UTC'}).format(new Date(day+'T12:00:00Z')):'—';
const money = n=>new Intl.NumberFormat('tr-TR',{style:'currency',currency:'TRY'}).format(n||0);
const safe = s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pieces = [{id:'GL-014',model:'Lara',size:36},{id:'GL-015',model:'Lara',size:38},{id:'GL-022',model:'Mira',size:38},{id:'GL-028',model:'Ada',size:40}];
const pieceName = id=>{const p=pieces.find(x=>x.id===id);return p ? p.model+' · '+p.size+' beden' : 'Özel dikim'};
const names={reserved:'Ayrıldı',fitting:'Prova',alteration:'Tadilatta',ready:'Teslime hazır',delivered:'Teslim edildi',out:'Kirada',cleaning:'Temizlikte',closed:'İade tamamlandı',cancelled:'İptal'};
const steps={sale:{reserved:['fitting','alteration','ready'],fitting:['alteration','ready'],alteration:['ready'],ready:['delivered']},rent:{reserved:['fitting','alteration','out'],fitting:['alteration','out'],alteration:['out'],out:['cleaning'],cleaning:['closed']}};
const seed=[
{id:'M-101',type:'sale',customer:'Defne Aras',piece:'',model:'Lina · özel dikim',fitting:today,start:add(today,4),total:24500,paid:6000,status:'fitting',note:'İlk prova'},
{id:'M-102',type:'rent',customer:'Ece Demir',piece:'GL-014',fitting:'',start:today,end:add(today,2),total:8500,paid:2500,deposit:0,status:'reserved',note:''},
{id:'M-103',type:'rent',customer:'Selin Akın',piece:'GL-022',fitting:'',start:add(today,-5),end:add(today,-1),total:7000,paid:7000,deposit:1500,status:'out',note:''},
{id:'M-104',type:'sale',customer:'Duru Kaya',piece:'GL-028',fitting:'',start:add(today,-2),total:18000,paid:18000,status:'delivered',stockFrom:add(today,-4),note:''}
];
const key='moliapp-retail-preview-v1';
function read(){try{return JSON.parse(sessionStorage.getItem(key))||seed}catch{return seed}}
let rows=read(),tab='all',quick='',date=today,detailId='',mode='sale';
function sync(next){try{sessionStorage.setItem(key,JSON.stringify(next));rows=next;return true}catch{toast('Bu tarayıcıda kayıt yapılamadı.');return false}}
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
  if(tab==='calendar'){calendar();return}
  const list=rows.filter(r=>(tab==='all'||r.type===tab)&&(!quick||stats[quick](r))).sort((a,b)=>a.start.localeCompare(b.start)||a.id.localeCompare(b.id));
  $('#pane').innerHTML='<div class="tools"><h2>'+safe(quickLabel[quick]||({all:'Mağaza işleri',sale:'Perakende satışlar',rent:'Kiralama kayıtları'}[tab]))+'</h2><span class="hint">'+list.length+' kayıt</span></div>'+
  (list.length?'<div class="scroll"><table class="records"><thead><tr><th>Müşteri</th><th>Gelinlik</th><th>Teslim / İade</th><th>Durum</th><th>Kalan</th><th></th></tr></thead><tbody>'+
  list.map(r=>'<tr><td><strong>'+safe(r.customer)+'</strong><small>'+safe(r.id)+' · '+(r.type==='sale'?'Satış':'Kiralama')+'</small></td><td>'+safe(clothing(r))+(r.piece?'<small>'+safe(r.piece)+'</small>':'')+'</td><td>'+fmt(r.start)+(r.end?'<small>İade '+fmt(r.end)+'</small>':'')+'</td><td>'+pill(r)+'</td><td class="money">'+money(Math.max(0,r.total-r.paid))+'</td><td><button class="btn" data-detail="'+safe(r.id)+'">Detay</button></td></tr>').join('')+'</tbody></table></div>':'<div class="empty">Bu görünümde kayıt yok.</div>');
}
function avail(id,day){
  const r=blocked(id,day,day);if(!r)return '<span class="available">Müsait</span>';
  const label=r.type==='sale'?(r.status==='delivered'?'Satıldı':'Satışa ayrıldı'):r.status==='cleaning'?'Temizlikte':overdue(r)&&day>=today?'İade gecikti':r.status==='out'&&day<=r.end?'Kirada':day>r.end?'Hazırlık':'Ayrıldı';
  return '<span class="tag '+(label==='İade gecikti'?'danger':'')+'">'+label+'</span>';
}
function calendar(){
  const days=Array.from({length:7},(_,i)=>add(date,i));
  $('#pane').innerHTML='<div class="tools"><h2>Gelinlik müsaitliği</h2><span class="hint">'+fmt(days[0])+' – '+fmt(days[6])+'</span></div><div class="chooser"><button class="btn" data-week="-7">Önceki hafta</button><button class="btn" data-week="7">Sonraki hafta</button><label>Tarih<input id="chosen-date" type="date" value="'+safe(date)+'" required></label></div><div class="scroll calendar-desktop"><table class="calendar"><thead><tr><th>Etiketli gelinlik</th>'+days.map(d=>'<th class="'+(d===today?'now':'')+'">'+fmt(d)+'</th>').join('')+'</tr></thead><tbody>'+
  pieces.map(p=>'<tr><td><strong>'+safe(p.model)+'</strong><small>'+p.id+' · '+p.size+' beden</small></td>'+days.map(d=>'<td>'+avail(p.id,d)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>'+
  '<div class="calendar-mobile">'+pieces.map(p=>'<div class="mobile-slot"><div><strong>'+safe(p.model)+'</strong><small>'+p.id+' · '+p.size+' beden</small></div>'+avail(p.id,date)+'</div>').join('')+'</div>';
}
const form=$('#entry');
form.elements.piece.innerHTML='<option value="">Seçin</option>'+pieces.map(p=>'<option value="'+p.id+'">'+p.id+' · '+p.model+' · '+p.size+' beden</option>').join('');
function editor(kind){
  mode=kind;form.reset();form.elements.start.value=tab==='calendar'?date:today;form.elements.end.value=add(form.elements.start.value,2);$('#form-error').hidden=true;
  $('#editor-title').textContent=mode==='rent'?'Yeni kiralama':'Yeni satış';root.querySelectorAll('[data-rent]').forEach(el=>el.hidden=mode!=='rent');form.elements.end.required=mode==='rent';$('#mode-label').hidden=mode==='rent';syncMode();$('#editor').showModal();
}
function syncMode(){const custom=mode==='sale'&&form.elements.saleMode.value==='custom';$('#piece-label').hidden=custom;$('#model-label').hidden=!custom;form.elements.piece.required=!custom;form.elements.model.required=custom}
form.elements.saleMode.addEventListener('change',syncMode);
function fail(msg){$('#form-error').textContent=msg;$('#form-error').hidden=false}
form.addEventListener('submit',e=>{
  e.preventDefault();const x=Object.fromEntries(new FormData(form));const custom=mode==='sale'&&x.saleMode==='custom';const r={id:'M-'+(Math.max(100,...rows.map(z=>Number(z.id.split('-')[1])))+1),type:mode,customer:x.customer.trim(),piece:custom?'':x.piece,model:custom?x.model.trim():'',fitting:x.fitting,start:x.start,end:mode==='rent'?x.end:'',total:Number(x.total),paid:Number(x.paid||0),deposit:mode==='rent'?Number(x.deposit||0):0,note:x.note.trim(),status:'reserved'};
  if(!r.customer||(custom&&!r.model))return fail('Müşteri ve ürün bilgisini girin.');
  if(r.end&&r.end<r.start)return fail('İade tarihi teslimden önce olamaz.');
  if(r.fitting&&r.fitting>r.start)return fail('Prova tarihi teslimden sonra olamaz.');
  if(r.paid>r.total)return fail('Kapora toplam tutarı aşamaz.');
  if(r.type==='sale'&&r.piece)r.stockFrom=today<r.start?today:r.start;
  if(r.piece&&blocked(r.piece,startBlock(r),endBlock(r)))return fail('Bu elbise seçilen tarihte müsait değil. Başka bir etiket veya tarih seçin.');
  if(!sync([...rows,r]))return fail('Kayıt saklanamadı.');
  $('#editor').close();tab=r.type;quick='';render();toast('Kayıt eklendi.');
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
function revise(patch){if(sync(rows.map(r=>r.id===detailId?{...r,...patch}:r))){render();detail(detailId);toast('Kayıt güncellendi.')}}
function detailError(msg){$('#detail-error').hidden=false;$('#detail-error').textContent=msg}
root.addEventListener('click',e=>{
  const b=e.target.closest('button');if(!b)return;const v=b.dataset;
  if(v.new)editor(v.new);
  if(v.close)document.getElementById(v.close).close();
  if(v.tab){tab=v.tab;quick='';render()}
  if(v.quick){tab='all';quick=quick===v.quick?'':v.quick;render()}
  if(v.detail)detail(v.detail);
  if(v.week){date=add(date,Number(v.week));calendar()}
  const r=rows.find(x=>x.id===detailId);
  if(r&&v.status&&(steps[r.type][r.status]||[]).includes(v.status)){
    if(v.status==='out'&&today<r.start)return detailError('Planlanan teslim tarihi henüz gelmedi.');
    revise({status:v.status,...(v.status==='cleaning'?{returnedOn:today}:v.status==='closed'?{readyOn:today}:{})});
  }
  if(r&&'refund' in v&&r.returnedOn&&!r.depositRefunded)revise({depositRefunded:true});
  if(r&&'recordPayment' in v){const i=$('#payment');const n=Number(i.value);if(!i.checkValidity()||n<=0)return detailError('Kalan tutarı aşmayan, geçerli bir ödeme girin.');revise({paid:Math.round((r.paid+n)*100)/100})}
});
root.addEventListener('change',e=>{if(e.target.id==='chosen-date'&&e.target.value&&e.target.checkValidity()){date=e.target.value;calendar();$('#chosen-date').focus()}});
render();
})();
