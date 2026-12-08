
const $=id=>document.getElementById(id);const weightFormatter=new Intl.NumberFormat('en-US',{minimumFractionDigits:1,maximumFractionDigits:1,useGrouping:false});const fmt=n=>weightFormatter.format(Number(n));const date=new Date();let day=date.toLocaleDateString('ru-RU');let stamp=String(date.getDate()).padStart(2,'0')+String(date.getMonth()+1).padStart(2,'0');$('today').textContent='Сегодня, '+day;
const stages=[{id:'g',code:'ЭП-001',name:'Обвалка говядины',daily:true},{id:'p',code:'ЭП-002',name:'Обвалка свинины',daily:true},{id:'m',code:'ЭП-003',name:'Разделка полуфабрикатов',daily:true},{id:'t',code:'ЭП-004',name:'Жиловка мяса',daily:true},{id:'l',code:'ЭП-005',name:'Разделка баранины',daily:false},{id:'f',code:'ЭП-006',name:'Подготовка фарша',daily:false}];
const stock=[
{id:'r1',name:'Полутуша говяжья',party:'ГВ-241',warehouse:'Сырьё',cell:'А-01',balance:386.400,stage:'g'},
{id:'r2',name:'Полутуша говяжья',party:'ГВ-242',warehouse:'Сырьё',cell:'А-02',balance:245.800,stage:'g'},
{id:'r3',name:'Четвертина говяжья',party:'ГВ-243',warehouse:'Сырьё',cell:'А-03',balance:182.600,stage:'g'},
{id:'r4',name:'Полутуша свиная',party:'СВ-108',warehouse:'Сырьё',cell:'Б-01',balance:312.100,stage:'p'},
{id:'r5',name:'Лопатка говяжья н/к',party:'ПФ-057',warehouse:'Полуфабрикаты',cell:'П-01',balance:94.500,stage:'g'},
{id:'r6',name:'Окорок свиной н/к',party:'ПФ-061',warehouse:'Полуфабрикаты',cell:'П-02',balance:71.300,stage:'p'},
{id:'r7',name:'Мясной блок говяжий',party:'ПФ-065',warehouse:'Полуфабрикаты',cell:'П-03',balance:126.000,stage:'m'},{id:'r8',name:'Говядина н/к',party:'ПФ-072',warehouse:'Полуфабрикаты',cell:'П-04',balance:140.200,stage:'t'},{id:'r9',name:'Полутуша баранья',party:'БР-017',warehouse:'Сырьё',cell:'В-01',balance:73.100,stage:'l'},{id:'r10',name:'Обрезь мясная',party:'ПФ-081',warehouse:'Полуфабрикаты',cell:'П-05',balance:92.400,stage:'f'}];
const products={g:[{id:'g1',name:'Лопатка говяжья б/к'},{id:'g2',name:'Тазобедренная часть б/к'},{id:'g3',name:'Грудинка говяжья б/к'},{id:'g4',name:'Обрезь говяжья'},{id:'g5',name:'Кость говяжья пищевая'},{id:'g6',name:'Жир-сырец говяжий'}],p:[{id:'p1',name:'Окорок свиной б/к'},{id:'p2',name:'Лопатка свиная б/к'},{id:'p3',name:'Корейка свиная'},{id:'p4',name:'Обрезь свиная'},{id:'p5',name:'Кость свиная'}],m:[{id:'m1',name:'Говядина жилованная'},{id:'m2',name:'Обрезь мясная'}]};
const scales=[{id:'s1',name:'Вход-01',color:'#1b629b',pale:'#e0effc',label:'Вход-01 — платформенные'},{id:'s2',name:'Выход-01',color:'#23734f',pale:'#e1f2e8',label:'Выход-01 — настольные'},{id:'s3',name:'Резерв-01',color:'#7751a3',pale:'#efe5fa',label:'Резерв-01 — универсальные'}];
const defaults={in:'s1',out:'s2'};
scales.forEach(s=>s.source='demo');
const scaleHistory=new Map(scales.map(s=>[s.id,{...s}]));
let scaleSettingsReady=false;
const manualWeights={in:null,out:null};
const pollState={in:{version:0,timer:null,controller:null,expires:0,sample:null},out:{version:0,timer:null,controller:null,expires:0,sample:null}};
const saveBusy={in:false,out:false};
let pollingPaused=false,manualTarget=null,manualDraft='';
let stage='g',material=null,selectedParty=null,selectedProduct=null,stageFilter=true,deleteId=null;
// The browser holds only the server's current journal projection, never seed entries.
let journal=[],journalReady=false,productionDay='',journalEpoch=0,journalSignature='',deleteBusy=false;
const pendingCapture={in:null,out:null};
const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const opt=(v,t)=>`<option value="${esc(v)}">${esc(t)}</option>`;
const stageCode=id=>stages.find(s=>s.id===id)?.code||id;
const scaleName=id=>getScale(id)?.name||id;

// A larger assortment makes the 24-button limit and overflow demonstrable.
products.g.push(...['Вырезка говяжья','Толстый край б/к','Тонкий край б/к','Шея говяжья б/к','Пашина говяжья','Покромка говяжья','Голяшка говяжья','Рёбра говяжьи','Антрекот говяжий','Верхняя часть бедра','Внутренняя часть бедра','Наружная часть бедра','Боковая часть бедра','Подлопаточная часть','Межрёберное мясо','Говядина жилованная 1 сорт','Говядина жилованная 2 сорт','Сухожилия говяжьи','Хрящи говяжьи','Обрезь жировая'].map((name,i)=>({id:'g'+(i+7),name})));
products.t=[{id:'t1',name:'Говядина жилованная высший сорт'},{id:'t2',name:'Говядина жилованная 1 сорт'},{id:'t3',name:'Говядина жилованная 2 сорт'}];products.l=[{id:'l1',name:'Лопатка баранья'},{id:'l2',name:'Окорок бараний'},{id:'l3',name:'Рёбра бараньи'}];products.f=[{id:'f1',name:'Фарш говяжий'},{id:'f2',name:'Фарш смешанный'}];
Object.values(products).forEach(list=>list.forEach((p,i)=>p.priority=i+1)); // smaller number = earlier display
// Demonstration of one party stored in two cells. Dates are sample data.
function sampleDate(ago){const d=new Date(date);d.setDate(d.getDate()-ago);return [d.getFullYear(),String(d.getMonth()+1).padStart(2,'0'),String(d.getDate()).padStart(2,'0')].join('-')}
const ages=[3,1,2,3,4,2,1,3,1,2];stock.forEach((r,i)=>r.partyDate=sampleDate(ages[i]));const split=stock.find(r=>r.id==='r1');split.balance=300;stock.push({...split,id:'r11',cell:'А-02',balance:86.4});
const cellKey=r=>r.warehouse+'|'+r.cell;const cellPairs=[...new Map(stock.map(r=>[cellKey(r),{warehouse:r.warehouse,cell:r.cell}])).values()];let allowed=new Set(cellPairs.map(cellKey));
const materialParts={'Полутуша говяжья':['Перед','Зад'],'Полутуша свиная':['Целая']};
let places=1,partValues=[],calcDraft='1',calcFresh=true,partsDraft=[];
const partsFor=()=>materialParts[material]||[];
function resetPlaces(resetCount=false){if(resetCount)places=1;const opts=partsFor();partValues=Array(places).fill(opts.length===1?opts[0]:'')}
function partsComplete(){return partsFor().length<=1||(partValues.length===places&&partValues.every(p=>partsFor().includes(p)))}
function partSummary(values){const grouped=new Map();for(const p of values.filter(Boolean))grouped.set(p,(grouped.get(p)||0)+1);return [...grouped].map(([p,n])=>p+' × '+n).join(' · ')}
function renderMeta(){const opts=partsFor(),ready=!!selectedParty;$('placesBtn').disabled=!ready;$('placesMinus').disabled=!ready||places<=1;$('placesPlus').disabled=!ready||places>=99;$('inputMeta').classList.toggle('no-part-choice',opts.length<=1);$('placesValue').textContent=places;$('partsBtn').hidden=opts.length<=1;$('partsBtn').disabled=!ready;$('partsBtn').classList.toggle('complete',partsComplete());$('partsBtn').classList.toggle('incomplete',!partsComplete());$('partsValue').textContent=partsComplete()?partSummary(partValues):'Указать · '+partValues.filter(Boolean).length+'/'+places;$('singlePart').hidden=opts.length!==1;$('singlePart').textContent=opts.length===1?'Часть: '+opts[0]:'';updateWeighButton('in')}
function showChoices(title,items,active,onChoose){$('choiceTitle').textContent=title;const grid=$('choiceOptions');grid.innerHTML=items.map((o,i)=>`<button class="choice-btn ${o.scale?'scale-option':''} ${o.id===active?'active':''}" data-choice="${i}" ${o.scale?'style="'+styleScale(o.id)+'"':''} aria-pressed="${o.id===active}">${esc(o.text)}${o.sub?`<small>${esc(o.sub)}</small>`:''}</button>`).join('');grid.querySelectorAll('button').forEach(b=>b.onclick=()=>{const id=items[Number(b.dataset.choice)].id;$('choiceDialog').close();onChoose(id)});$('choiceDialog').showModal()}
$('cancelChoice').onclick=()=>$('choiceDialog').close();
function changePlaces(n){
    if(!selectedParty||!Number.isInteger(n)||n<1||n>99)return false;
    if(n!==places){
        const prev=partValues,opts=partsFor();
        places=n;
        partValues=Array.from({length:n},(_,i)=>opts.length===1?opts[0]:opts.includes(prev[i])?prev[i]:'');
    }
    renderMeta();
    return true;
}
$('placesMinus').onclick=()=>changePlaces(places-1);
$('placesPlus').onclick=()=>changePlaces(places+1);
$('placesBtn').onclick=()=>{if(!selectedParty)return;calcDraft=String(places);calcFresh=true;$('placesContext').textContent=material+' · '+selectedParty;$('calcError').hidden=true;renderCalc();$('placesDialog').showModal()};
function renderCalc(){$('calcValue').textContent=calcDraft||'0';$('applyPlaces').disabled=!/^[1-9]\d?$/.test(calcDraft)}
$('calcKeys').innerHTML=['1','2','3','4','5','6','7','8','9','C','0','⌫'].map(k=>`<button class="calc-key ${k==='C'||k==='⌫'?'action':''}" data-digit="${k}" aria-label="${k==='C'?'Очистить':k==='⌫'?'Удалить цифру':k}">${k}</button>`).join('');$('calcKeys').querySelectorAll('button').forEach(b=>b.onclick=()=>{const k=b.dataset.digit;if(k==='C'){calcDraft='';calcFresh=false}else if(k==='⌫'){calcDraft=calcDraft.slice(0,-1);calcFresh=false}else{const base=calcFresh?'':calcDraft;const next=(base+k).replace(/^0+(?=\d)/,'');calcFresh=false;if(next.length<=2)calcDraft=next}renderCalc()});
$('cancelPlaces').onclick=()=>$('placesDialog').close();$('applyPlaces').onclick=()=>{const n=Number(calcDraft);if(!Number.isInteger(n)||n<1||n>99){$('calcError').hidden=false;return}if(changePlaces(n))$('placesDialog').close()};
$('partsBtn').onclick=()=>{if(!selectedParty||partsFor().length<=1)return;partsDraft=Array.from({length:places},(_,i)=>partValues[i]||'');$('partsContext').textContent=material+' · партия '+selectedParty+' · мест: '+places;renderPartsDialog();$('partsDialog').showModal()};
function renderPartsDialog(){const opts=partsFor();$('partsList').innerHTML=partsDraft.map((value,i)=>`<div class="part-row"><span class="part-row-label">Место ${i+1}</span><div class="part-options">${opts.map((p,j)=>`<button class="part-option ${p===value?'active':''}" data-place="${i}" data-part="${j}" aria-pressed="${p===value}">${esc(p)}</button>`).join('')}</div></div>`).join('');$('partsList').querySelectorAll('button').forEach(b=>b.onclick=()=>{partsDraft[Number(b.dataset.place)]=opts[Number(b.dataset.part)];const scroll=$('partsList').scrollTop;renderPartsDialog();$('partsList').scrollTop=scroll});$('partsProgress').textContent='Заполнено '+partsDraft.filter(Boolean).length+' из '+places;$('applyParts').disabled=!partsDraft.every(p=>opts.includes(p))}
$('cancelParts').onclick=()=>$('partsDialog').close();$('applyParts').onclick=()=>{if(!partsDraft.every(p=>partsFor().includes(p)))return;partValues=[...partsDraft];$('partsDialog').close();renderMeta()};
const scaleChoice={...defaults};const journalItem={in:'',out:''};const sum=rows=>rows.reduce((a,j)=>a+j.weight,0);const stageName=id=>stages.find(s=>s.id===id)?.name||id;const sortedProducts=()=>[...(products[stage]||[])].sort((a,b)=>a.priority-b.priority||a.name.localeCompare(b.name,'ru'));const getScale=id=>scales.find(s=>s.id===id)||scaleHistory.get(id);const styleScale=id=>{const s=getScale(id)||{color:'#68716a',pale:'#eeeeee'};return `--scale-color:${s.color};--scale-pale:${s.pale};--scale-text:${s.textColor||s.color}`};
function canDemo(kind){return scaleSettingsReady&&scales.some(s=>s.id===scaleChoice[kind]&&s.source==='demo')}
function canManualSave(kind){return canDemo(kind)&&Number.isFinite(manualWeights[kind])&&manualWeights[kind]>0}
function normalizedWeight(raw){
    if(typeof raw!=='string'||!/^-?\d+(\.\d+)?$/.test(raw))return null;
    const n=Number(raw);
    if(!Number.isFinite(n)||n<=0)return null;
    const [whole,frac='']=raw.split('.');
    const rest=frac.replace(/0+$/,'');
    return whole.replace(/^0+(?=\d)/,'')+(rest?'.'+rest:'');
}
function currentSample(data,elapsed){
    if(!data||data.ok!==true||data.freshness!=='current'||data.overload===true||
        typeof data.weight_kg!=='string'||!/^-?\d+(\.\d+)?$/.test(data.weight_kg))return null;
    const ttl=Number(data.valid_for_ms)-elapsed;
    if(!Number.isFinite(ttl)||ttl<=0)return null;
    return {raw:data.weight_kg,weight:normalizedWeight(data.weight_kg),stable:data.stable===true,
        expires:performance.now()+ttl};
}
function canPhysicalSave(kind){
    const p=pollState[kind];
    return scaleSettingsReady&&!canDemo(kind)&&!pollingPaused&&!document.hidden&&
        p.sample?.stable===true&&p.sample.weight!==null&&performance.now()<p.expires;
}
function canWeigh(kind){
    return !saveBusy[kind]&&(!!pendingCapture[kind]||(journalReady&&(canManualSave(kind)||canPhysicalSave(kind))));
}
function selectionReady(kind){return kind==='in'?!!material&&!!selectedParty&&partsComplete():!!selectedProduct}
function updateWeighButton(kind){
    const button=$('weighSave-'+kind);
    button.textContent=pendingCapture[kind]&&!saveBusy[kind]?'Повторить запись':'Взвесить';
    button.disabled=(!pendingCapture[kind]&&!selectionReady(kind))||!canWeigh(kind);
}
function scaleUnavailableMessage(kind){
    if(!journalReady)return 'SQLite: журнал недоступен. Дождитесь загрузки.';
    if(!scaleSettingsReady)return 'Настройки весов не загружены.';
    if(canDemo(kind))return canManualSave(kind)?'':'Введите массу касанием индикатора.';
    if(canPhysicalSave(kind))return '';
    return 'Дождитесь актуального стабильного положительного веса.';
}
function setMessage(kind,text){$('message-'+kind).textContent=text}
function showReading(kind,value,status,state){
    const box=$('reading-'+kind), label=$('reading-status-'+kind);
    $('weight-'+kind).textContent=value==null?'—':value;
    label.textContent=status;box.dataset.state=state;box.title=status;
    box.setAttribute('aria-label',(canDemo(kind)?'Ввести вес вручную. ':'Показания весов. ')+(value??'Нет показания')+' кг. '+status);
    updateWeighButton(kind);
}
function resetReading(kind){
    if(canDemo(kind)){
        manualWeights[kind]=null;showReading(kind,null,'Коснитесь для ввода','manual');
    }else if(!scaleSettingsReady){showReading(kind,null,'Настройки недоступны','error')}
}
function stopPoll(kind){
    const p=pollState[kind];p.version++;clearTimeout(p.timer);p.controller?.abort();p.controller=null;p.expires=0;p.sample=null;updateWeighButton(kind);
}
function startPoll(kind){
    stopPoll(kind);
    const p=pollState[kind],version=p.version,id=scaleChoice[kind];
    if(!scaleSettingsReady||canDemo(kind)||pollingPaused||document.hidden)return;
    showReading(kind,null,'Подключение…','waiting');
    async function tick(){
        if(version!==p.version)return;
        const controller=new AbortController();p.controller=controller;
        const started=performance.now(),timeout=setTimeout(()=>controller.abort(),2500);
        try{
            const r=await fetch('/api/workstation/scales/'+encodeURIComponent(id)+'/reading',{cache:'no-store',signal:controller.signal});
            const data=await r.json();
            if(version!==p.version)return;
            const sample=r.ok?currentSample(data,performance.now()-started):null;
            if(sample){
                p.sample=sample;p.expires=sample.expires;
                // Round only the visible value; the original sample remains in pollState for saving.
                const value=fmt(data.weight_kg);
                showReading(kind,value,data.message||'Актуально',data.stable===true?'stable':'unstable');
            }else{
                p.expires=0;p.sample=null;showReading(kind,null,data.ok?'Показание устарело':data.message||data.error||'Нет показания',data.error_code==='connecting'?'waiting':'error');
            }
        }catch(e){
            if(version===p.version){p.expires=0;p.sample=null;showReading(kind,null,'Нет связи с сервером АРМ','error')}
        }finally{
            clearTimeout(timeout);
            if(version===p.version){p.controller=null;p.timer=setTimeout(tick,500)}
        }
    }
    tick();
}
function pauseScalePolling(value){
    pollingPaused=value;
    for(const k of ['in','out']){
        if(value){stopPoll(k);if(!canDemo(k))showReading(k,null,'Опрос приостановлен','waiting')}
        else startPoll(k);
    }
}
window.pauseScalePolling=pauseScalePolling;
document.addEventListener('visibilitychange',()=>{
    for(const k of ['in','out']){
        if(document.hidden){stopPoll(k);if(!canDemo(k))showReading(k,null,'Опрос приостановлен','waiting')}
        else startPoll(k);
    }
});
setInterval(()=>{
    for(const k of ['in','out']){
        const p=pollState[k];
        if(p.expires&&performance.now()>=p.expires){p.expires=0;p.sample=null;showReading(k,null,'Показание устарело','error')}
    }
},100);
function manualValue(){
    if(!/^\d{1,6}([,.]\d{1,3})?$/.test(manualDraft))return null;
    const v=Number(manualDraft.replace(',','.'));
    return Number.isFinite(v)&&v>=0?v:null;
}
function renderManual(){
    $('manualWeightValue').textContent=manualDraft||'0';
    $('applyManualWeight').disabled=manualValue()===null;
}
function openManual(kind){
    if(!canDemo(kind))return;
    manualTarget={kind,id:scaleChoice[kind]};
    manualDraft=manualWeights[kind]===null?'':String(manualWeights[kind]).replace('.',',');
    $('manualWeightContext').textContent=scaleName(scaleChoice[kind])+' · '+(kind==='in'?'Вход сырья':'Выход ГП');
    $('manualWeightError').hidden=true;renderManual();$('manualWeightDialog').showModal();
}
$('manualWeightKeys').innerHTML=['1','2','3','4','5','6','7','8','9',',','0','⌫','C'].map(k=>'<button type="button" class="calc-key" data-key="'+k+'">'+k+'</button>').join('');
$('manualWeightKeys').querySelectorAll('button').forEach(b=>b.onclick=()=>{
    const k=b.dataset.key;
    if(k==='C')manualDraft='';
    else if(k==='⌫')manualDraft=manualDraft.slice(0,-1);
    else if(k===','){if(!manualDraft.includes(','))manualDraft=(manualDraft||'0')+','}
    else {const next=(manualDraft+k).replace(/^0+(?=\d)/,'');if(/^\d{1,6}(,\d{0,3})?$/.test(next))manualDraft=next}
    renderManual();
});
$('cancelManualWeight').onclick=()=>$('manualWeightDialog').close();
$('applyManualWeight').onclick=()=>{
    if(!manualTarget||manualValue()===null)return;
    const {kind,id}=manualTarget;
    if(canDemo(kind)&&scaleChoice[kind]===id){
        manualWeights[kind]=manualValue();
        showReading(kind,fmt(manualWeights[kind]),'Ручной ввод · коснитесь для изменения','manual');
        if(kind==='in')renderMeta();else renderOutput();
    }
    $('manualWeightDialog').close();
};
$('manualWeightDialog').addEventListener('close',()=>{manualTarget=null;manualDraft=''});

function renderStage(){const quick=stages.filter(s=>s.daily).slice(0,4),rest=stages.filter(s=>!quick.some(q=>q.id===s.id));$('stageCount').textContent='Активных: '+stages.length;const extra=rest.find(s=>s.id===stage);$('stageButtons').innerHTML=quick.map(s=>`<button class="stage-btn ${stage===s.id?'active':''}" data-stage="${s.id}" aria-pressed="${stage===s.id}"><small>${esc(s.code)}</small>${esc(s.name)}</button>`).join('')+(rest.length?`<button class="overflow-select touch-selector ${extra?'active':''}" id="stageMore" aria-haspopup="dialog">${extra?esc(extra.name):'Другие этапы…'}</button>`:'');$('stageButtons').querySelectorAll('button[data-stage]').forEach(b=>b.onclick=()=>setStage(b.dataset.stage));if($('stageMore'))$('stageMore').onclick=()=>showChoices('Другие этапы производства',rest.map(s=>({id:s.id,text:s.name,sub:s.code})),stage,setStage)}
function availableStock(){return stock.filter(r=>allowed.has(cellKey(r))&&(!stageFilter||r.stage===stage)&&r.balance>0)}
function materialRows(){const result=new Map();for(const r of availableStock()){if(!result.has(r.name))result.set(r.name,{name:r.name,balance:0});result.get(r.name).balance+=r.balance}return [...result.values()].sort((a,b)=>a.name.localeCompare(b.name,'ru'))}
function partyRows(){const map=new Map();for(const r of availableStock().filter(r=>r.name===material)){const key=r.party;if(!map.has(key))map.set(key,{id:key,party:r.party,name:r.name,partyDate:r.partyDate,balance:0,locations:[]});const p=map.get(key);p.balance+=r.balance;p.locations.push({warehouse:r.warehouse,cell:r.cell,balance:r.balance});}return [...map.values()].sort((a,b)=>a.partyDate.localeCompare(b.partyDate)||a.party.localeCompare(b.party,'ru'))}
function bindRows(container,callback){container.querySelectorAll('tr[data-key]').forEach(tr=>{const choose=()=>callback(tr.dataset.key);tr.onclick=choose;tr.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();choose()}}})}
function renderInput(){const mats=materialRows();if(!mats.some(r=>r.name===material)){material=null;selectedParty=null;resetPlaces()}const parties=partyRows();if(!parties.some(r=>r.id===selectedParty)){selectedParty=null;resetPlaces()};$('materialBody').innerHTML=mats.length?mats.map(r=>`<tr tabindex="0" class="pickrow ${r.name===material?'selected':''}" data-key="${esc(r.name)}" aria-selected="${r.name===material}"><td>${esc(r.name)}</td><td class="num">${fmt(r.balance)}</td></tr>`).join(''):'<tr><td colspan="2" class="empty">Нет материалов</td></tr>';
$('partyBody').innerHTML=parties.length?parties.map(r=>{const loc=r.locations.map(l=>l.warehouse+' / '+l.cell);const location=loc.length===1?loc[0]:new Set(r.locations.map(l=>l.warehouse)).size===1?r.locations[0].warehouse+' / '+r.locations.map(l=>l.cell).join(', '):loc.join('; ');return `<tr tabindex="0" class="pickrow ${r.id===selectedParty?'selected':''}" data-key="${esc(r.id)}" aria-selected="${r.id===selectedParty}"><td><div class="party-main"><span class="party-code">${esc(r.party)}</span><span class="party-date">${r.partyDate.split('-').reverse().join('.')}</span></div><span class="party-location">${esc(location)}</span></td><td class="num">${fmt(r.balance)}</td></tr>`}).join(''):`<tr><td colspan="2" class="empty">${material?'Нет доступных партий':'Выберите материал в таблице выше'}</td></tr>`;
bindRows($('materialBody'),key=>{if(material!==key){material=key;selectedParty=null;resetPlaces();resetReading('in');renderInput();setMessage('in','Выбран материал: '+key+' · выберите партию')}});bindRows($('partyBody'),key=>{if(selectedParty!==key){selectedParty=key;resetPlaces();resetReading('in');renderInput();setMessage('in',material+' · партия '+key)}});$('settingsSummary').textContent='Ячеек: '+allowed.size;renderMeta()}
function renderOutput(){const rows=sortedProducts(),quick=rows.slice(0,24),more=rows.slice(24);if(!rows.some(p=>p.id===selectedProduct))selectedProduct=null;$('productGrid').innerHTML=quick.map(p=>`<button class="product-btn ${p.id===selectedProduct?'active':''}" data-product="${p.id}" aria-pressed="${p.id===selectedProduct}"><span>${esc(p.name)}</span><span class="product-weight">Сегодня: ${fmt(sum(journal.filter(j=>j.kind==='out'&&j.stage===stage&&j.item===p.id)))} кг</span></button>`).join('')||'<div class="empty">Нет продукции этапа</div>';$('productGrid').querySelectorAll('button').forEach(b=>b.onclick=()=>chooseProduct(b.dataset.product));$('moreProducts').hidden=!more.length;$('productMore').textContent=more.find(p=>p.id===selectedProduct)?.name||'Выбрать ещё ('+more.length+')…';$('productMore').onclick=()=>showChoices('Остальная готовая продукция',more.map(p=>({id:p.id,text:p.name})),selectedProduct,chooseProduct);$('productMore').classList.toggle('active',more.some(p=>p.id===selectedProduct));$('productCount').textContent='Позиций: '+rows.length+' · кнопок: '+quick.length;updateWeighButton('out')}
function chooseProduct(id){selectedProduct=id;resetReading('out');renderOutput();setMessage('out','Выбрано: '+sortedProducts().find(p=>p.id===id).name)}
function renderScale(kind){
    const id=scaleChoice[kind],el=$('weigh-'+kind);el.setAttribute('style',styleScale(id));
    const b=$('scale-'+kind);b.textContent=scaleName(id);b.title=getScale(id)?.label||scaleName(id);
    const display=$('reading-'+kind);display.classList.toggle('manual',canDemo(kind));
    display.setAttribute('aria-haspopup',canDemo(kind)?'dialog':'false');
    display.onclick=()=>openManual(kind);
    $('reading-label-'+kind).textContent=canDemo(kind)?'РУЧНОЙ ВВОД · КГ':'ПОКАЗАНИЯ ВЕСОВ · КГ';
    resetReading(kind);startPoll(kind);
}
function renderJournal(kind){const scope=journal.filter(j=>j.stage===stage&&j.kind===kind).sort((a,b)=>b.created_at.localeCompare(a.created_at)||b.id.localeCompare(a.id));const planned=kind==='in'?stock.filter(r=>r.stage===stage):sortedProducts();const names=[...new Set([...planned.map(r=>r.name),...scope.map(j=>j.name)])].sort((a,b)=>a.localeCompare(b,'ru'));if(journalItem[kind]&&!names.includes(journalItem[kind]))journalItem[kind]='';$('journalItem-'+kind).textContent=journalItem[kind]||'Вся номенклатура';$('journalItem-'+kind).classList.toggle('active',!!journalItem[kind]);$('journalItem-'+kind).onclick=()=>showChoices('Отбор номенклатуры — '+(kind==='in'?'Вход':'Выход'),[{id:'',text:'Вся номенклатура'},...names.map(n=>({id:n,text:n}))],journalItem[kind],id=>{journalItem[kind]=id;renderJournal(kind)});const rows=scope.filter(j=>!journalItem[kind]||j.name===journalItem[kind]);$('journalContext-'+kind).textContent=stageCode(stage)+' · '+day;$('sumScope-'+kind).textContent=fmt(sum(scope));$('filteredTotal-'+kind).hidden=!journalItem[kind];$('sumFiltered-'+kind).textContent=fmt(sum(rows));$('journalCount-'+kind).textContent=rows.length+(journalItem[kind]?' из '+scope.length:'')+' записей';$('journalBody-'+kind).innerHTML=rows.length?rows.map(j=>`<tr><td><span class="time-tag" style="${journalScaleStyle(j)}" title="${esc(j.scale_name||scaleName(j.scale))}">${esc(j.time)}</span><span class="delivery-tag ${esc(j.delivery)}" title="${esc(deliveryLabel(j.delivery))}">${esc(deliveryLabel(j.delivery))}</span></td><td>${esc(j.name)}${kind==='in'&&j.parts?.length?`<span class="record-meta">${esc(partSummary(j.parts))}</span>`:''}</td>${kind==='in'?`<td>${esc(j.party)}</td><td class="num places-cell">${esc(j.places??'—')}</td>`:''}<td class="num"><strong>${fmt(j.weight)}</strong></td><td><button class="del" data-id="${j.id}" aria-label="Удалить ${esc(j.name)} ${fmt(j.weight)} кг" title="Удалить">×</button></td></tr>`).join(''):`<tr><td colspan="${kind==='in'?6:4}" class="empty">${journalReady?'Нет взвешиваний':'Журнал SQLite загружается или недоступен'}</td></tr>`;$('journalBody-'+kind).querySelectorAll('.del').forEach(b=>b.onclick=()=>{deleteId=b.dataset.id;const j=journal.find(j=>j.id===deleteId);$('deleteText').textContent=stageCode(j.stage)+' · '+(j.kind==='in'?'Вход':'Выход')+' · '+j.name+(j.kind==='in'?' · '+j.party:'')+' · '+fmt(j.weight)+' кг'+(j.kind==='in'&&j.places?' · мест: '+j.places:'')+'.';$('deleteDialog').showModal()})}
function setStage(id){if(!stages.some(s=>s.id===id)||stage===id)return;stage=id;material=null;selectedParty=null;selectedProduct=null;resetPlaces();for(const k of ['in','out']){journalItem[k]='';resetReading(k);setMessage(k,k==='in'?'Выберите материал и партию':'Выберите готовую продукцию')}renderStage();renderInput();renderOutput();renderJournal('in');renderJournal('out')}
$('stageFilter').onchange=e=>{stageFilter=e.target.checked;material=null;selectedParty=null;resetPlaces();resetReading('in');renderInput();setMessage('in','Выберите материал и партию')};
$('openSettings').onclick=()=>{const warehouses=[...new Set(cellPairs.map(r=>r.warehouse))];$('settingsList').innerHTML=warehouses.map(w=>`<div class="warehouse-title">${esc(w)}</div>${cellPairs.filter(r=>r.warehouse===w).map(r=>`<label class="cell-check"><input type="checkbox" data-cell="${esc(cellKey(r))}" ${allowed.has(cellKey(r))?'checked':''}> Ячейка ${esc(r.cell)}</label>`).join('')}`).join('');$('settingsError').hidden=true;$('settingsDialog').showModal()};$('selectAllCells').onclick=()=>$('settingsList').querySelectorAll('input').forEach(c=>c.checked=true);$('clearCells').onclick=()=>$('settingsList').querySelectorAll('input').forEach(c=>c.checked=false);$('cancelSettings').onclick=()=>$('settingsDialog').close();$('applySettings').onclick=()=>{const next=new Set([...$('settingsList').querySelectorAll('input:checked')].map(c=>c.dataset.cell));if(!next.size){$('settingsError').hidden=false;return}allowed=next;$('settingsDialog').close();material=null;selectedParty=null;resetPlaces();resetReading('in');renderInput();setMessage('in','Настройки складов и ячеек применены')};
function selectionKey(kind){
    return JSON.stringify(kind==='in'?[stage,material,selectedParty,places,partValues,[...allowed].sort()]:[stage,selectedProduct]);
}
function deliveryLabel(state){
    return ({synced:'Доставлено',pending:'Не доставлено',uncertain:'Сверка 1С',conflict:'Конфликт'})[state]||'Не доставлено';
}
function journalScaleStyle(j){
    if(!/^#[0-9a-f]{6}$/i.test(j.scale_color||''))return styleScale(j.scale);
    const channels=j.scale_color.slice(1).match(/../g).map(v=>parseInt(v,16));
    const color=values=>'#'+values.map(v=>Math.round(v).toString(16).padStart(2,'0')).join('');
    return '--scale-color:'+j.scale_color+';--scale-pale:'+color(channels.map(n=>n*.17+255*.83))+';--scale-text:'+color(channels.map(n=>n*.60));
}
function requestUuid(){
    const crypto=window.crypto;
    if(crypto.randomUUID)return crypto.randomUUID();
    const b=crypto.getRandomValues(new Uint8Array(16));
    b[6]=(b[6]&15)|64;b[8]=(b[8]&63)|128;
    const h=Array.from(b,n=>n.toString(16).padStart(2,'0')).join('');
    return h.slice(0,8)+'-'+h.slice(8,12)+'-'+h.slice(12,16)+'-'+h.slice(16,20)+'-'+h.slice(20);
}
async function journalRequest(path,method='GET',payload){
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),method==='GET'?10000:15000);
    try{
        const options={method,cache:'no-store',signal:controller.signal,headers:{Accept:'application/json'}};
        if(method!=='GET'){
            options.headers['Content-Type']='application/json';options.headers['X-ARM-Settings']='1';options.body=JSON.stringify(payload);
        }
        const r=await fetch(path,options);
        const data=await r.json();
        if(!r.ok){
            const err=new Error(data.error||'Ошибка SQLite: HTTP '+r.status);
            err.definitive=r.status>=400&&r.status<500;throw err;
        }
        return data;
    }finally{clearTimeout(timeout)}
}
async function refreshJournal(){
    const epoch=++journalEpoch;
    try{
        const data=await journalRequest('/api/weighings');
        if(epoch!==journalEpoch)return false;
        if(typeof data.day!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(data.day)||!Array.isArray(data.records))throw new Error('Неверный ответ журнала.');
        const signature=JSON.stringify([data.day,data.records]),changed=signature!==journalSignature||!journalReady;
        journalReady=true;
        productionDay=data.day;day=data.day.split('-').reverse().join('.');
        stamp=data.day.slice(8,10)+data.day.slice(5,7);$('today').textContent='Сегодня, '+day;
        if(changed){
            journalSignature=signature;
            journal=data.records.map(r=>({...r,weight:Number(r.weight_kg)}));
            renderJournal('in');renderJournal('out');renderOutput();
        }
        // Only an actual delivery confirmation changes the state to "synced".
        $('journalSyncStatus').textContent='SQLite · не доставлено операций: '+data.pending_operations+
            ' · записей прошлых дней: '+data.previous_pending+' · справочники локальные';
        for(const kind of ['in','out'])updateWeighButton(kind);
        return true;
    }catch(e){
        if(epoch===journalEpoch){
            const wasReady=journalReady;journalReady=false;
            $('journalSyncStatus').textContent='SQLite недоступна · показаны последние загруженные данные';
            if(wasReady||!journal.length){renderJournal('in');renderJournal('out')}
            for(const kind of ['in','out'])updateWeighButton(kind);
        }
        return false;
    }
}
async function saveWeighing(kind){
    if(!canWeigh(kind))return;
    let entry=pendingCapture[kind];
    if(!entry){
        if(!selectionReady(kind))return;
        const isIn=kind==='in',r=isIn?partyRows().find(r=>r.id===selectedParty):sortedProducts().find(p=>p.id===selectedProduct);
        if(!r)return;
        const manual=canDemo(kind),id=scaleChoice[kind],weight=manual?String(manualWeights[kind]):pollState[kind].sample.weight;
        if(isIn&&Number(weight)>r.balance){setMessage(kind,'Вес превышает доступный остаток партии.');return}
        try{
            entry={selection:selectionKey(kind),payload:{
                id:requestUuid(),day:productionDay,kind,stage,item:r.id,name:r.name,
                party:isIn?r.party:'ГП-'+stamp+'-'+stageCode(stage).slice(-3),
                locations:isIn?r.locations.map(({warehouse,cell})=>({warehouse,cell})):[],
                scale:id,weight_kg:weight,places:isIn?places:null,
                parts:isIn?(partsFor().length===1?Array(places).fill(partsFor()[0]):partsFor().length>1?[...partValues]:[]):[]
            }};
        }catch(e){setMessage(kind,'Не удалось сформировать UUID операции.');return}
        pendingCapture[kind]=entry;
    }
    saveBusy[kind]=true;updateWeighButton(kind);setMessage(kind,'Сохранение в SQLite…');
    try{
        const result=await journalRequest('/api/weighings','POST',entry.payload);
        if(result.id!==entry.payload.id||!result.record)throw new Error('Нет подтверждения SQLite.');
        pendingCapture[kind]=null;
        const record=result.record;
        // Do not overwrite a different selection that the operator made during I/O.
        if(selectionKey(kind)===entry.selection&&scaleChoice[kind]===entry.payload.scale){
            resetReading(kind);
            if(kind==='in'){resetPlaces(true);renderMeta()}
        }
        const refreshed=await refreshJournal();
        setMessage(kind,'Сохранено в SQLite: '+record.name+' · '+fmt(record.weight_kg)+' кг'+
            (kind==='in'?' · мест: '+record.places:'')+(refreshed?'':' · не удалось обновить журнал'));
    }catch(e){
        if(e.definitive){
            pendingCapture[kind]=null;
            setMessage(kind,e.message);await refreshJournal();
        }else{
            // A lost response may have followed a commit. Retry the same UUID and
            // same selection, not a new operation with a new weight.
            setMessage(kind,'Результат записи неизвестен. Нажмите «Повторить запись» для проверки прежней операции.');
            await refreshJournal();
        }
    }finally{saveBusy[kind]=false;updateWeighButton(kind)}
}
for(const kind of ['in','out']){
    const scale=$('scale-'+kind);
    scale.onclick=()=>showChoices('Выбор весов — '+(kind==='in'?'Вход сырья':'Выход ГП'),scales.map(s=>({id:s.id,text:s.name,sub:s.label.split(' — ')[1],scale:true})),scaleChoice[kind],id=>{
        scaleChoice[kind]=id;renderScale(kind);if(kind==='in')renderMeta();else renderOutput();
        setMessage(kind,scaleUnavailableMessage(kind)||'Выбраны весы: '+scaleName(id));
    });
    $('weighSave-'+kind).onclick=()=>saveWeighing(kind);
    renderScale(kind);
}
$('cancelDelete').onclick=()=>{if(!deleteBusy){$('deleteDialog').close();deleteId=null}};
$('confirmDelete').onclick=async()=>{
    const j=journal.find(r=>r.id===deleteId);if(!j||deleteBusy)return;
    deleteBusy=true;$('confirmDelete').disabled=true;$('cancelDelete').disabled=true;
    try{
        await journalRequest('/api/weighings/'+encodeURIComponent(j.id),'DELETE',{});
        $('deleteDialog').close();deleteId=null;
        const refreshed=await refreshJournal();
        setMessage(j.kind,'Удаление сохранено в SQLite'+(refreshed?'':' · не удалось обновить журнал'));
    }catch(e){$('deleteText').textContent=e.definitive?e.message:'Результат удаления неизвестен. Повторите удаление той же записи.'}
    finally{deleteBusy=false;$('confirmDelete').disabled=false;$('cancelDelete').disabled=false}
};

renderStage();renderInput();renderOutput();renderJournal('in');renderJournal('out');
refreshJournal();
setInterval(()=>{if(!document.hidden&&!saveBusy.in&&!saveBusy.out&&!deleteBusy)refreshJournal()},3000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshJournal()});

/* Both manual and physical weighings are saved by Flask in SQLite. */
function applyArmScaleSettings(data){
    const sourceLabels={demo:'Ручной ввод',serial:'COM / USB',controller5:'Controller 5',massagateway:'MassaGateway'};
    const mapped=data.scales.map(s=>{
        const channels=s.color.slice(1).match(/../g).map(v=>parseInt(v,16));
        const pale='#'+channels.map(n=>Math.round(n*.17+255*.83).toString(16).padStart(2,'0')).join('');
        const textColor='#'+channels.map(n=>Math.round(n*.60).toString(16).padStart(2,'0')).join('');
        return {...s,pale,textColor,label:s.name+' — '+(sourceLabels[s.source]||s.source)};
    });
    for(const s of scales)scaleHistory.set(s.id,{...s});
    scales.splice(0,scales.length,...mapped);
    for(const s of scales)scaleHistory.set(s.id,{...s});
    Object.assign(defaults,data.default_scales);
    Object.assign(scaleChoice,defaults);
    scaleSettingsReady=true;
    for(const kind of ['in','out'])renderScale(kind);
    renderInput();renderOutput();renderJournal('in');renderJournal('out');
    for(const kind of ['in','out'])setMessage(kind,scaleUnavailableMessage(kind)||(kind==='in'?'Выберите материал и партию':'Выберите готовую продукцию'));
}
function armSettingsUnavailable(){
    scaleSettingsReady=false;
    renderMeta();renderOutput();
    for(const kind of ['in','out']){manualWeights[kind]=null;renderScale(kind);setMessage(kind,scaleUnavailableMessage(kind))}
}
window.applyArmScaleSettings=applyArmScaleSettings;
window.armSettingsUnavailable=armSettingsUnavailable;
