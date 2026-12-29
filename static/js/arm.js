
const $=id=>document.getElementById(id);const weightFormatter=new Intl.NumberFormat('en-US',{minimumFractionDigits:1,maximumFractionDigits:1,useGrouping:false});const fmt=n=>weightFormatter.format(Number(n));
// Stock tables must show small deductions which the one-decimal scale display hides.
const stockFormatter=new Intl.NumberFormat('en-US',{minimumFractionDigits:1,maximumFractionDigits:3,useGrouping:false});
const fmtStock=n=>stockFormatter.format(Number(n));const date=new Date();let day=date.toLocaleDateString('ru-RU');let stamp=String(date.getDate()).padStart(2,'0')+String(date.getMonth()+1).padStart(2,'0');$('today').textContent='Сегодня, '+day;
const stages=[],stock=[];let products={},stageMaterials={},materialParts={},materialPartOptionsByUID={},catalogSignature='',stageSyncState=null;
const scales=[{id:'s1',name:'Вход-01',color:'#1b629b',pale:'#e0effc',label:'Вход-01 — платформенные'},{id:'s2',name:'Выход-01',color:'#23734f',pale:'#e1f2e8',label:'Выход-01 — настольные'},{id:'s3',name:'Резерв-01',color:'#7751a3',pale:'#efe5fa',label:'Резерв-01 — универсальные'}];
const defaults={in:'s1',out:'s2'};
scales.forEach(s=>s.source='demo');
const scaleHistory=new Map(scales.map(s=>[s.id,{...s}]));
let scaleSettingsReady=false,scaleSelectionInitialized=false;
const manualWeights={in:null,out:null};
const pollState={in:{expires:0,sample:null},out:{expires:0,sample:null}};
let scaleStream=null,streamEpoch=0,streamRetry=null,lastStreamFrame=0;
let streamOfflineSince=null,httpPollAbort=null;
const STREAM_ERROR_GRACE_MS=6000;
const STREAM_WATCHDOG_MS=6000;
const saveBusy={in:false,out:false};
let pollingPaused=false,manualTarget=null,manualDraft='';
let material=null,selectedMaterialUID=null,selectedParty=null,selectedProduct=null,deleteId=null;
const STAGE_SELECTION_KEY='arm-obvalka.selected-stages.v1';
const stageChoice={in:'',out:''};
try{
    const saved=JSON.parse(window.localStorage?.getItem(STAGE_SELECTION_KEY)||'{}');
    for(const kind of ['in','out'])if(typeof saved?.[kind]==='string')stageChoice[kind]=saved[kind];
}catch(_){}
function persistStageChoices(){
    try{window.localStorage?.setItem(STAGE_SELECTION_KEY,JSON.stringify(stageChoice))}catch(_){}
}

const INPUT_SORT_STORAGE_KEY='arm-obvalka.input-sort.v1';
let minimumStockKg=20;
const inputSort=(()=>{
    const sort={material:{key:'name',direction:'asc'},party:{key:'date',direction:'asc'}};
    try{
        const saved=JSON.parse(window.localStorage?.getItem(INPUT_SORT_STORAGE_KEY)||'{}');
        for(const table of ['material','party']){
            const allowed=table==='material'?['name','balance']:['date','balance'];
            if(allowed.includes(saved?.[table]?.key)&&['asc','desc'].includes(saved[table].direction)){
                sort[table]={key:saved[table].key,direction:saved[table].direction};
            }
        }
    }catch(_){/* A disabled/private storage still permits interactive sorting. */}
    return sort;
})();
function orderInputRows(rows,table){
    const {key,direction}=inputSort[table],sign=direction==='asc'?1:-1;
    return rows.sort((a,b)=>{
        const primary=key==='balance'?a.balance-b.balance:
            table==='material'?a.name.localeCompare(b.name,'ru'):a.partyDate.localeCompare(b.partyDate);
        const tie=table==='material'?a.name.localeCompare(b.name,'ru'):a.party.localeCompare(b.party,'ru');
        return primary*sign||tie||String(a.id||'').localeCompare(String(b.id||''));
    });
}
function renderInputSortHeaders(){
    for(const [table,columns] of [['material',[['name','materialSortName'],['balance','materialSortBalance']]],
                                   ['party',[['date','partySortDate'],['balance','partySortBalance']]]]){
        for(const [key,id] of columns){
            const active=inputSort[table].key===key,asc=inputSort[table].direction==='asc';
            $(id+'Arrow').textContent=active?(asc?'▲':'▼'):'';
            $(id+'Header').setAttribute('aria-sort',active?(asc?'ascending':'descending'):'none');
        }
    }
}
function selectInputSort(table,key){
    const current=inputSort[table];
    current.direction=current.key===key&&current.direction==='asc'?'desc':'asc';
    current.key=key;
    try{window.localStorage?.setItem(INPUT_SORT_STORAGE_KEY,JSON.stringify(inputSort))}catch(_){}
    renderInput();
}
function applyArmMinimumStock(value){
    if(typeof value!=='number'||!Number.isFinite(value)||value<0||value>1e9)return;
    if(minimumStockKg===value)return;
    minimumStockKg=value;
    reconcileRememberedParties();
    renderInput();
}
window.applyArmMinimumStock=applyArmMinimumStock;
// The browser holds only the server's current journal projection, never seed entries.
let journal=[],journalReady=false,productionDay='',journalEpoch=0,journalSignature='',deleteBusy=false;
const STAGE_PARTY_STORAGE_KEY='arm-obvalka.stage-party.v1';
let stagePartyDay='',stagePartyMemory=new Map();
function persistStageParties(){
    if(!stagePartyDay)return;
    try{window.localStorage?.setItem(STAGE_PARTY_STORAGE_KEY,JSON.stringify({
        day:stagePartyDay,entries:[...stagePartyMemory]
    }))}catch(_){}
}
function loadStageParties(day){
    if(stagePartyDay===day)return;
    stagePartyDay=day;stagePartyMemory=new Map();
    try{
        const saved=JSON.parse(window.localStorage?.getItem(STAGE_PARTY_STORAGE_KEY)||'null');
        if(saved?.day===day&&Array.isArray(saved.entries)){
            for(const pair of saved.entries){
                if(!Array.isArray(pair)||pair.length!==2)continue;
                const [id,ref]=pair;
                if(typeof id==='string'&&ref&&typeof ref.materialKey==='string'&&
                   typeof ref.party==='string'&&(ref.batchUID===null||typeof ref.batchUID==='string')){
                    stagePartyMemory.set(id,ref);
                }
            }
        }
    }catch(_){}
    persistStageParties();
}
function forgetStageParty(id=stageChoice.in){
    if(stagePartyMemory.delete(id))persistStageParties();
}
function rememberStageParty(row){
    if(!stageChoice.in||!productionDay||stagePartyDay!==productionDay||!row)return;
    const ref={batchUID:row.batchUID||null,materialKey:inputMaterialKey(row),party:row.party};
    if(JSON.stringify(stagePartyMemory.get(stageChoice.in))===JSON.stringify(ref))return;
    stagePartyMemory.set(stageChoice.in,ref);persistStageParties();
}
const pendingCapture={in:null,out:null};
const CAPTURE_STORAGE_PREFIX='arm-obvalka.pending-capture.v1.';
const captureKey=kind=>CAPTURE_STORAGE_PREFIX+kind;
function readPendingCapture(kind){
    const raw=window.localStorage.getItem(captureKey(kind));
    if(raw===null)return null;
    const entry=JSON.parse(raw);
    if(!entry||entry.payload?.kind!==kind||typeof entry.payload.id!=='string'||
       !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(entry.payload.id))
        throw new Error('Повреждена сохранённая операция.');
    return entry;
}
function persistPendingCapture(kind,entry){
    const previous=readPendingCapture(kind);
    if(previous&&previous.payload.id!==entry.payload.id)
        throw new Error('В другом окне есть неподтверждённая операция.');
    window.localStorage.setItem(captureKey(kind),JSON.stringify(entry));
    if(readPendingCapture(kind)?.payload.id!==entry.payload.id)
        throw new Error('Не удалось сохранить UUID операции.');
    pendingCapture[kind]=entry;
}
function clearPendingCapture(kind,entry){
    try{
        if(readPendingCapture(kind)?.payload.id===entry.payload.id)
            window.localStorage.removeItem(captureKey(kind));
    }catch(e){console.warn('ARM pending capture cleanup:',e)}
    if(pendingCapture[kind]?.payload.id===entry.payload.id)pendingCapture[kind]=null;
}
async function captureStatus(entry){
    const data=await journalRequest('/api/weighings/'+encodeURIComponent(entry.payload.id)+'/capture-status');
    if(data?.id!==entry.payload.id||typeof data.committed!=='boolean'||(data.committed&&!data.record))
        throw new Error('Некорректный ответ проверки операции.');
    return data;
}
async function restorePendingCaptures(){
    if(document.body.classList.contains('remote-view'))return;
    const entries=[];
    // Restore both directions before awaiting any network request.
    for(const kind of ['in','out']){
        let entry;
        try{entry=readPendingCapture(kind)}catch(e){
            setMessage(kind,'Не удалось прочитать сохранённую операцию: '+e.message);
            continue;
        }
        if(!entry)continue;
        pendingCapture[kind]=entry;saveBusy[kind]=true;
        entries.push([kind,entry]);
    }
    if(entries.length)renderStage();
    for(const [kind] of entries)updateWeighButton(kind);
    await Promise.all(entries.map(async ([kind,entry])=>{
        try{
            const result=await captureStatus(entry);
            if(result.committed){
                clearPendingCapture(kind,entry);
                setMessage(kind,'Восстановлено подтверждение SQLite: '+result.record.name+' · '+fmt(result.record.weight_kg)+' кг');
                await refreshJournal();
            }else setMessage(kind,'Есть неподтверждённое взвешивание. Нажмите «Повторить запись».');
        }catch(e){setMessage(kind,'Не удалось проверить ранее начатую операцию. Нажмите «Повторить запись».')}
        finally{saveBusy[kind]=false;renderStage();updateWeighButton(kind)}
    }));
}
const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const opt=(v,t)=>`<option value="${esc(v)}">${esc(t)}</option>`;
const stageName=id=>stages.find(s=>s.id===id)?.name||id;
const stageShortId=id=>String(id).replace(/-/g,'').slice(-8);
const scaleName=id=>getScale(id)?.name||id;


let places=0,partValues=[],calcDraft='0',calcFresh=true,partsDraft=[];
const materialBinding=()=>(stageMaterials[stageChoice.in]||[]).find(m=>selectedMaterialUID?m.id===selectedMaterialUID:m.name===material);
const partsFor=()=>{
    const bound=materialBinding();
    if(bound)return [...(materialPartOptionsByUID[bound.id]||[])].sort((a,b)=>a.priority-b.priority||a.id.localeCompare(b.id));
    return (materialParts[material]||[]).map((name,i)=>({id:name,name,priority:i+1}));
};
function partPresetMaterialKey(){
    if(!selectedParty||!selectedMaterialUID)return null;
    // Stable 1C UID is shared across stages; legacy name-only items stay stage-scoped.
    return selectedMaterialUID.startsWith('legacy:')?
        JSON.stringify(['legacy',stageChoice.in,selectedMaterialUID]):selectedMaterialUID;
}
function rememberedPartValues(){
    const key=partPresetMaterialKey(),opts=partsFor();
    return key&&opts.length>1?
        window.armPartPresets?.get(key,places,opts.map(p=>p.id))||null:null;
}
function resetPlaces(resetCount=false){
    if(resetCount)places=0;
    partValues=rememberedPartValues()||Array(places).fill('');
}
function partsComplete(){const opts=partsFor();return places>0&&(opts.length<=1||(partValues.length===places&&partValues.every(id=>opts.some(p=>p.id===id))))}
function partSummary(values,options=partsFor()){const names=new Map(options.map(p=>[p.id,p.name]));const grouped=new Map();for(const part of values.filter(Boolean)){const name=names.get(part)||part;grouped.set(name,(grouped.get(name)||0)+1)}return [...grouped].map(([name,n])=>name+' × '+n).join(' · ')}
function renderMeta(){const opts=partsFor(),ready=!!selectedParty,usesParts=opts.length>1;$('placesBtn').disabled=!ready;$('placesMinus').disabled=!ready||places<=0;$('placesPlus').disabled=!ready||places>=99;$('inputMeta').classList.toggle('no-part-choice',!usesParts);$('placesValue').textContent=places;$('partsBtn').hidden=!usesParts;$('partsBtn').disabled=!ready||places===0;$('partsBtn').classList.toggle('complete',partsComplete());$('partsBtn').classList.toggle('incomplete',!partsComplete());$('partsValue').textContent=partsComplete()?partSummary(partValues):'Указать · '+partValues.filter(Boolean).length+'/'+places;$('singlePart').hidden=true;$('singlePart').textContent='';updateWeighButton('in')}
function showChoices(title,items,active,onChoose){$('choiceTitle').textContent=title;const grid=$('choiceOptions');grid.innerHTML=items.map((o,i)=>`<button class="choice-btn ${o.scale?'scale-option':''} ${o.id===active?'active':''}" data-choice="${i}" ${o.scale?'style="'+styleScale(o.id)+'"':''} aria-pressed="${o.id===active}">${esc(o.text)}${o.sub?`<small>${esc(o.sub)}</small>`:''}</button>`).join('');grid.querySelectorAll('button').forEach(b=>b.onclick=()=>{const id=items[Number(b.dataset.choice)].id;$('choiceDialog').close();onChoose(id)});$('choiceDialog').showModal()}
$('cancelChoice').onclick=()=>$('choiceDialog').close();
function changePlaces(n){
    if(!selectedParty||!Number.isInteger(n)||n<0||n>99)return false;
    if(n!==places){
        places=n;
        // Part presets are exact: changing 3 to 4 places must not reuse a 3-place composition.
        resetPlaces();
    }
    renderMeta();
    return true;
}
$('placesMinus').onclick=()=>changePlaces(places-1);
$('placesPlus').onclick=()=>changePlaces(places+1);
$('placesBtn').onclick=()=>{if(!selectedParty)return;calcDraft=String(places);calcFresh=true;$('placesContext').textContent=material+' · '+selectedParty;$('calcError').hidden=true;renderCalc();$('placesDialog').showModal()};
function renderCalc(){$('calcValue').textContent=calcDraft||'0';$('applyPlaces').disabled=!/^(0|[1-9]\d?)$/.test(calcDraft)}
$('calcKeys').innerHTML=['1','2','3','4','5','6','7','8','9','C','0','⌫'].map(k=>`<button class="calc-key ${k==='C'||k==='⌫'?'action':''}" data-digit="${k}" aria-label="${k==='C'?'Очистить':k==='⌫'?'Удалить цифру':k}">${k}</button>`).join('');$('calcKeys').querySelectorAll('button').forEach(b=>b.onclick=()=>{const k=b.dataset.digit;if(k==='C'){calcDraft='';calcFresh=false}else if(k==='⌫'){calcDraft=calcDraft.slice(0,-1);calcFresh=false}else{const base=calcFresh?'':calcDraft;const next=(base+k).replace(/^0+(?=\d)/,'');calcFresh=false;if(next.length<=2)calcDraft=next}renderCalc()});
$('cancelPlaces').onclick=()=>$('placesDialog').close();$('applyPlaces').onclick=()=>{const n=Number(calcDraft);if(calcDraft===''||!Number.isInteger(n)||n<0||n>99){$('calcError').hidden=false;return}if(changePlaces(n))$('placesDialog').close()};
$('partsBtn').onclick=()=>{if(!selectedParty||places===0||partsFor().length<=1)return;partsDraft=Array.from({length:places},(_,i)=>partValues[i]||'');$('partsContext').textContent=material+' · партия '+selectedParty+' · мест: '+places;renderPartsDialog();$('partsDialog').showModal()};
function renderPartsDialog(){const opts=partsFor();$('partsList').innerHTML=partsDraft.map((value,i)=>`<div class="part-row"><span class="part-row-label">Место ${i+1}</span><div class="part-options">${opts.map((p,j)=>`<button class="part-option ${p.id===value?'active':''}" data-place="${i}" data-part="${j}" aria-pressed="${p.id===value}">${esc(p.name)}</button>`).join('')}</div></div>`).join('');$('partsList').querySelectorAll('button').forEach(b=>b.onclick=()=>{partsDraft[Number(b.dataset.place)]=opts[Number(b.dataset.part)].id;const scroll=$('partsList').scrollTop;renderPartsDialog();$('partsList').scrollTop=scroll});$('partsProgress').textContent='Заполнено '+partsDraft.filter(Boolean).length+' из '+places;$('applyParts').disabled=!partsDraft.every(id=>opts.some(p=>p.id===id))}
$('cancelParts').onclick=()=>$('partsDialog').close();$('applyParts').onclick=()=>{
    const opts=partsFor();
    if(partsDraft.length!==places||!partsDraft.every(id=>opts.some(p=>p.id===id)))return;
    partValues=[...partsDraft];
    const key=partPresetMaterialKey();
    if(key)window.armPartPresets?.set(key,places,partValues,opts.map(p=>p.id));
    $('partsDialog').close();renderMeta();
};
const scaleChoice={...defaults};const journalItem={in:'',out:''};const sum=rows=>rows.reduce((a,j)=>a+(j.action==='error'?0:j.weight),0);const sortedProducts=()=>[...(products[stageChoice.out]||[])].sort((a,b)=>a.priority-b.priority||a.name.localeCompare(b.name,'ru'));const getScale=id=>scales.find(s=>s.id===id)||scaleHistory.get(id);const styleScale=id=>{const s=getScale(id)||{color:'#68716a',pale:'#eeeeee'};return `--scale-color:${s.color};--scale-pale:${s.pale};--scale-text:${s.textColor||s.color}`};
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
    if(document.body.classList.contains('remote-view'))return false;
    return !saveBusy[kind]&&(!!pendingCapture[kind]||(journalReady&&(canManualSave(kind)||canPhysicalSave(kind))));
}
function selectionReady(kind){
    if(!stages.some(s=>s.id===stageChoice[kind]))return false;
    return kind==='in'?!!material&&!!selectedParty&&partsComplete():!!selectedProduct;
}
// Only the FIRST missing step is shown, in the same order as the operator's flow.
function weighBlockReason(kind){
    if(saveBusy[kind])return 'Сохранение…';
    // A pending operation can be retried with its original UUID and payload.
    if(pendingCapture[kind])return '';
    if(!journalReady)return 'Дождитесь актуализации журнала';
    if(!stages.some(s=>s.id===stageChoice[kind]))return 'Выберите этап';
    if(kind==='in'){
        if(!material)return 'Выберите номенклатуру';
        if(!selectedParty)return 'Выберите партию';
        if(places===0)return 'Укажите количество мест';
        if(!partsComplete())return 'Выберите части';
    }else if(!selectedProduct)return 'Выберите продукцию';
    if(!scaleSettingsReady)return 'Настройте весы';
    if(!scales.some(s=>s.id===scaleChoice[kind]))return 'Выберите весы';
    if(canDemo(kind))return canManualSave(kind)?'':'Введите массу';
    return canPhysicalSave(kind)?'':'Стабилизация весов';
}
function updateWeighButton(kind){
    const button=$('weighSave-'+kind);
    const replay=!!pendingCapture[kind]&&!saveBusy[kind];
    const label=replay?'Повторить запись':'Взвесить';
    const reason=weighBlockReason(kind);
    const disabled=!!reason||(!pendingCapture[kind]&&!selectionReady(kind))||!canWeigh(kind);
    button.textContent=label;
    button.disabled=disabled;
    button.dataset.hint=disabled?(reason||'Взвешивание недоступно'):'';
    button.title=disabled?button.dataset.hint:label;
    button.setAttribute('aria-label',disabled?label+'. '+button.dataset.hint:label);
}
function scaleUnavailableMessage(kind){
    if(!journalReady)return '';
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
function physicalKinds(){
    return ['in','out'].filter(k=>scaleSettingsReady&&!canDemo(k)&&scales.some(s=>s.id===scaleChoice[k]));
}
function clearPhysical(kind,status,state){
    const p=pollState[kind];p.expires=0;p.sample=null;
    if(!canDemo(kind))showReading(kind,null,status,state);
    else updateWeighButton(kind);
}
function stopStream(status='Подключение…',state='waiting',keepFresh=false){
    streamEpoch++;
    clearTimeout(streamRetry);streamRetry=null;
    if(httpPollAbort){httpPollAbort.abort();httpPollAbort=null}
    const previous=scaleStream;scaleStream=null;
    if(previous)previous.close();
    // Planned SSE rotation may preserve ONLY the existing, time-limited sample.
    // The sample's 2-second expiry still prevents stale accounting writes.
    if(!keepFresh)for(const k of ['in','out'])clearPhysical(k,status,state);
}
function activeStream(){
    return !document.body.classList.contains('remote-view')&&!pollingPaused&&!document.hidden&&physicalKinds().length>0;
}
function metadataChanged(data){
    return JSON.stringify(data.default_scales)!==JSON.stringify(defaults)||
        JSON.stringify(data.scales.map(({id,name,color,source})=>({id,name,color,source})))!==
        JSON.stringify(scales.map(({id,name,color,source})=>({id,name,color,source})));
}
async function reloadScaleMetadata(epoch){
    try{
        const response=await fetch('/api/workstation/scales',{cache:'no-store'});
        if(!response.ok)throw new Error('settings');
        const data=await response.json();
        if(epoch!==streamEpoch)return;
        if(metadataChanged(data))applyArmScaleSettings(data);
        else startPoll();
    }catch(e){
        if(epoch===streamEpoch&&activeStream())
            streamRetry=setTimeout(()=>reloadScaleMetadata(epoch),1500);
    }
}
function retryStream(refreshMetadata=false){
    const now=performance.now();
    if(streamOfflineSince===null)streamOfflineSince=now;
    const failedLong=now-streamOfflineSince>=STREAM_ERROR_GRACE_MS;
    stopStream(failedLong?'Нет связи с сервером АРМ':'Восстановление соединения с АРМ…',
               failedLong?'error':'waiting');
    if(!activeStream())return;
    const epoch=streamEpoch;
    if(failedLong){startHttpPolling(epoch);return}
    streamRetry=setTimeout(()=>{
        if(epoch!==streamEpoch||!activeStream())return;
        if(refreshMetadata)reloadScaleMetadata(epoch);
        else startPoll();
    },1000);
}
// Reserve HTTP polling for systems whose SSE connections repeatedly fail.
// This endpoint uses the same server-side snapshot/TTL as the SSE stream;
// it does NOT keep a successful weighing alive longer than its original TTL.
function startHttpPolling(epoch){
    let lastSettingsCheck=performance.now();
    async function poll(){
        if(epoch!==streamEpoch||!activeStream())return;
        const kinds=physicalKinds(),ids=[...new Set(kinds.map(k=>scaleChoice[k]))];
        const started=performance.now(),controller=new AbortController();
        httpPollAbort=controller;
        const deadline=setTimeout(()=>controller.abort(),3000);
        let values;
        try{
            values=await Promise.all(ids.map(async id=>{
                try{
                    const response=await fetch('/api/workstation/scales/'+encodeURIComponent(id)+'/reading',
                                              {cache:'no-store',signal:controller.signal});
                    if(!response.ok)throw new Error('HTTP '+response.status);
                    return [id,await response.json(),true];
                }catch(e){return [id,{ok:false,message:'Нет связи с сервером АРМ'},false]}
            }));
        }finally{
            clearTimeout(deadline);
            if(httpPollAbort===controller)httpPollAbort=null;
        }
        if(epoch!==streamEpoch||!activeStream())return;
        if(values.some(([, ,connected])=>connected))streamOfflineSince=null;
        const elapsed=performance.now()-started;
        for(const kind of kinds){
            const item=values.find(([id])=>id===scaleChoice[kind]);
            const data=item?.[1],sample=currentSample(data,elapsed);
            if(sample){
                pollState[kind].sample=sample;pollState[kind].expires=sample.expires;
                showReading(kind,fmt(data.weight_kg),data.message||'Актуально',
                            data.stable===true?'stable':'unstable');
            }else{
                clearPhysical(kind,data?.ok?'Показание устарело':data?.message||'Нет показания',
                              data?.error_code==='connecting'?'waiting':'error');
            }
        }
        // Refresh metadata periodically; changed settings must invalidate the
        // previous physical scale selection even while operating in fallback.
        if(performance.now()-lastSettingsCheck>15000){
            lastSettingsCheck=performance.now();
            try{
                const response=await fetch('/api/workstation/scales',{cache:'no-store'});
                if(response.ok){
                    const config=await response.json();
                    if(epoch!==streamEpoch)return;
                    if(metadataChanged(config)){applyArmScaleSettings(config);return}
                }
            }catch(_){/* Polling continues; do not extend stale samples. */}
        }
        if(epoch===streamEpoch&&activeStream())streamRetry=setTimeout(poll,750);
    }
    void poll();
}
function startPoll(keepFresh=false){
    stopStream(pollingPaused||document.hidden?'Опрос приостановлен':'Подключение…',
               'waiting',keepFresh===true);
    if(!activeStream())return;
    const epoch=streamEpoch;
    // Coalesce the two renderScale calls when settings/defaults change.
    Promise.resolve().then(()=>{
        if(epoch!==streamEpoch||!activeStream())return;
        const kinds=physicalKinds(),ids=[...new Set(kinds.map(k=>scaleChoice[k]))];
        const url='/api/workstation/scales/stream?'+ids.map(id=>'id='+encodeURIComponent(id)).join('&');
        const started=performance.now();
        let anchor=null,lastSent=null,source;
        try{source=new EventSource(url)}catch(e){retryStream();return}
        scaleStream=source;lastStreamFrame=started;
        const current=()=>epoch===streamEpoch&&scaleStream===source;
        source.addEventListener('readings',event=>{
            if(!current())return;
            try{
                const frame=JSON.parse(event.data),now=performance.now();
                if(!Number.isSafeInteger(frame.sent_ms)||!frame.readings||
                    (lastSent!==null&&frame.sent_ms<lastSent))throw new Error('frame');
                if(anchor===null)anchor=frame.sent_ms;
                lastSent=frame.sent_ms;lastStreamFrame=now;
                // Upper bound on delivery delay: first event was sent after this
                // connection started. Never refresh TTL by merely receiving old data.
                const delay=Math.max(0,now-started-(frame.sent_ms-anchor));
                for(const k of kinds){
                    const data=frame.readings[scaleChoice[k]];
                    const p=pollState[k],sample=currentSample(data,delay);
                    if(sample){
                        p.sample=sample;p.expires=sample.expires;
                        showReading(k,fmt(data.weight_kg),data.message||'Актуально',data.stable===true?'stable':'unstable');
                    }else{
                        clearPhysical(k,data?.ok?'Показание устарело':data?.message||'Нет показания',
                            data?.error_code==='connecting'?'waiting':'error');
                    }
                }
                // Only a fully processed frame confirms SSE has recovered.
                streamOfflineSince=null;
            }catch(e){retryStream()}
        });
        source.addEventListener('settings',()=>{
            if(!current())return;
            stopStream('Настройки весов изменились','waiting');
            reloadScaleMetadata(streamEpoch);
        });
        source.addEventListener('restart',()=>{
            if(current())startPoll(true); // Expected 120-second rollover: not an outage.
        });
        source.onerror=()=>{if(current())retryStream(anchor===null)};
    });
}
function pauseScalePolling(value){
    pollingPaused=value;
    if(value)streamOfflineSince=null;
    startPoll();
}
window.pauseScalePolling=pauseScalePolling;
document.addEventListener('visibilitychange',()=>{
    if(document.hidden)streamOfflineSince=null;
    startPoll();
});
window.addEventListener('pagehide',()=>{
    streamOfflineSince=null;
    stopStream('Опрос приостановлен','waiting');
});
window.addEventListener('pageshow',()=>{
    streamOfflineSince=null;
    startPoll();
});
setInterval(()=>{
    const now=performance.now();
    for(const k of ['in','out']){
        const p=pollState[k];
        if(p.expires&&now>=p.expires)clearPhysical(k,'Показание устарело','error');
    }
    if(scaleStream&&now-lastStreamFrame>STREAM_WATCHDOG_MS)retryStream();
},250);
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

function renderStage(){
    const warning=stageSyncState?.state==='fallback'?'Этапы предыдущего дня — 1С недоступна':stageSyncState?.state==='not_configured'?'Локальные этапы — 1С не настроена':'';
    for(const kind of ['in','out']){
        const button=$('stageSelect-'+kind),selected=stages.find(s=>s.id===stageChoice[kind]);
        button.textContent=selected?.name||'Выберите этап…';
        button.classList.toggle('active',!!selected);
        button.title=[selected?.name||'Выберите этап',warning].filter(Boolean).join(' · ');
        button.disabled=!stages.length||saveBusy[kind]||!!pendingCapture[kind];
        button.onclick=()=>showChoices('Этап производства — '+(kind==='in'?'Вход сырья':'Выход ГП'),stages.map(s=>({id:s.id,text:s.name})),stageChoice[kind],id=>setStage(kind,id));
    }
}
function availableStock(targetStage=stageChoice.in){return stock.filter(r=>r.stage===targetStage&&r.balance>0)}
// The SQLite stock catalog holds the authoritative snapshot, not local weigh deductions.
// Until 1C confirms an input operation, reserve its weight in the displayed balance.
function unconfirmedInputWeights(){
    const byUID=new Map(),legacy=new Map();
    for(const entry of journal){
        if(entry.kind!=='in'||entry.delivery==='synced'||entry.action==='error')continue;
        const weight=Number(entry.weight);
        if(!Number.isFinite(weight)||weight<=0)continue;
        // A batch UID, not its visible name or stage, identifies shared stock.
        if(entry.batchUID){
            byUID.set(entry.batchUID,(byUID.get(entry.batchUID)||0)+weight);
        }else{
            // Historical API clients without batchUID are still supported.
            const key=JSON.stringify([entry.stage,entry.name,entry.party]);
            legacy.set(key,(legacy.get(key)||0)+weight);
        }
    }
    return r=>(r.batchUID?(byUID.get(r.batchUID)||0):0)+
        (legacy.get(JSON.stringify([r.stage,r.name,r.party]))||0);
}
function inputBatchKey(r){
    return r.batchUID||JSON.stringify([r.stage,r.materialUID||r.name,r.party]);
}
function inputMaterialKey(r){
    return r.materialUID||'legacy:'+r.name;
}
function reconciledStageBatches(targetStage=stageChoice.in){
    const result=new Map(),pendingFor=unconfirmedInputWeights();
    for(const r of availableStock(targetStage)){
        const key=inputBatchKey(r);
        if(!result.has(key))result.set(key,{
            stage:r.stage,name:r.name,party:r.party,partyDate:r.partyDate,
            description:r.partyDescription||'',batchUID:r.batchUID||null,
            materialUID:r.materialUID||null,sourceBalance:0,pendingWeight:0,balance:0
        });
        const row=result.get(key);
        if(!row.description&&r.partyDescription)row.description=r.partyDescription;
        // Canonical 1C UID means the same balance is a replicated snapshot,
        // not an additional physical lot. Old demo cells have no UID and SUM.
        if(r.batchUID)row.sourceBalance=Math.max(row.sourceBalance,r.balance);
        else row.sourceBalance+=r.balance;
    }
    for(const row of result.values()){
        row.pendingWeight=pendingFor(row);
        row.balance=row.sourceBalance-row.pendingWeight;
    }
    return [...result.values()];
}
function materialRows(targetStage=stageChoice.in){
    const groups=new Map();
    for(const r of reconciledStageBatches(targetStage)){
        const id=inputMaterialKey(r);
        if(!groups.has(id))groups.set(id,{id,uid:r.materialUID,name:r.name,
            balance:0,sourceBalance:0,pendingWeight:0});
        const entry=groups.get(id);
        entry.sourceBalance+=r.sourceBalance;
        entry.pendingWeight+=r.pendingWeight;
        entry.balance+=r.balance;
    }
    for(const r of stageMaterials[targetStage]||[]){
        if(!groups.has(r.id))groups.set(r.id,{id:r.id,uid:r.id,name:r.name,
            balance:0,sourceBalance:0,pendingWeight:0});
    }
    return orderInputRows([...groups.values()]
        .filter(r=>r.sourceBalance>=minimumStockKg),'material');
}
function partyRows(){
    const chosen=selectedMaterialUID;
    return orderInputRows(reconciledStageBatches()
        .filter(r=>chosen?inputMaterialKey(r)===chosen:r.name===material)
        .filter(r=>r.sourceBalance>=minimumStockKg)
        .map(r=>({...r,id:r.party})),'party');
}
function bindRows(container,callback){container.querySelectorAll('tr[data-key]').forEach(tr=>{const choose=()=>callback(tr.dataset.key);tr.onclick=choose;tr.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();choose()}}})}
// Match physical batches by UID only across stages; legacy demo batches may
// be restored within their own stage, never transferred by their display name.
function selectableStageParty(ref,targetStage=stageChoice.in){
    if(!ref)return null;
    const eligible=new Set(materialRows(targetStage).filter(r=>r.balance>0).map(r=>r.id));
    return reconciledStageBatches(targetStage).find(r=>
        r.sourceBalance>=minimumStockKg&&r.balance>0&&eligible.has(inputMaterialKey(r))&&
        (ref.batchUID?r.batchUID===ref.batchUID:
            !r.batchUID&&inputMaterialKey(r)===ref.materialKey&&r.party===ref.party))||null;
}
function currentStageParty(){
    return selectedParty?partyRows().find(r=>r.id===selectedParty&&r.balance>0)||null:null;
}
function preserveInputParts(){
    if(!Number.isInteger(places)||places<0||places>99)places=0;
    // Selecting another batch of the same material restores the same composition.
    // Never carry over part IDs from a different material or place count.
    resetPlaces();
}
function restoreStageParty(previous=null){
    if(!stageChoice.in||!journalReady||stagePartyDay!==productionDay)return;
    const remembered=stagePartyMemory.get(stageChoice.in);
    const row=(previous?.batchUID?selectableStageParty(previous):null)||
        selectableStageParty(remembered);
    if(row){
        material=row.name;selectedMaterialUID=inputMaterialKey(row);selectedParty=row.party;
        preserveInputParts();rememberStageParty(row);
    }else{
        selectedParty=null;
        const chosen=remembered&&materialRows().find(r=>r.id===remembered.materialKey&&r.balance>0);
        if(chosen){material=chosen.name;selectedMaterialUID=chosen.id;}
        forgetStageParty();preserveInputParts();
    }
}
function reconcileRememberedParties(){
    // Only prune after the authoritative catalog and journal are both loaded.
    if(!journalReady||stagePartyDay!==productionDay)return;
    for(const [id,ref] of stagePartyMemory){
        if(!stages.some(s=>s.id===id)||!selectableStageParty(ref,id))forgetStageParty(id);
    }
}
function selectMaterialRow(id){
    const row=materialRows().find(r=>r.id===id)||materialRows().find(r=>r.name===id);
    if(!row||row.balance<=0)return;
    if(selectedMaterialUID===row.id)return;
    material=row.name;
    selectedMaterialUID=row.id;
    selectedParty=null;
    forgetStageParty();
    resetPlaces();
    resetReading('in');
    renderInput();
    setMessage('in','Выбран материал: '+row.name+' · выберите партию');
}
function renderInput(){
    const mats=materialRows();
    const chosen=mats.find(r=>selectedMaterialUID?r.id===selectedMaterialUID:r.name===material);
    if(!chosen||chosen.balance<=0){
        if(selectedParty){forgetStageParty();resetReading('in');}
        material=null;selectedMaterialUID=null;selectedParty=null;resetPlaces();
    }else{
        material=chosen.name;selectedMaterialUID=chosen.id;
    }
    const parties=partyRows();
    const selected=parties.find(r=>r.id===selectedParty&&r.balance>0);
    if(!selected){
        if(selectedParty){forgetStageParty();resetReading('in');}
        selectedParty=null;resetPlaces();
    }else if(journalReady){rememberStageParty(selected);preserveInputParts();}
    const repeatedNames=new Set();
    const names=new Set();
    for(const row of mats){
        if(names.has(row.name))repeatedNames.add(row.name);
        names.add(row.name);
    }
    $('materialBody').innerHTML=mats.length?mats.map(r=>`<tr tabindex="${r.balance>0?'0':'-1'}"
        class="pickrow ${r.balance>0?'':'disabled'} ${r.id===selectedMaterialUID?'selected':''}"
        ${r.balance>0?'data-key="'+esc(r.id)+'"':''} aria-disabled="${r.balance<=0}"
        aria-selected="${r.id===selectedMaterialUID}"><td>${esc(r.name)}
        ${repeatedNames.has(r.name)?`<span class="material-uid">UID: ${esc(r.uid||r.id)}</span>`:''}
        ${r.balance<=0?' · Нет остатков':''}
        ${r.pendingWeight>0?`<span class="stock-reserved">−${fmtStock(r.pendingWeight)} кг не подтверждено</span>`:''}</td>
        <td class="num" title="По каталогу: ${fmtStock(r.sourceBalance)} кг; не подтверждено: ${fmtStock(r.pendingWeight)} кг">${fmtStock(r.balance)}</td></tr>`).join(''):
        '<tr><td colspan="2" class="empty">Нет материалов</td></tr>';
    $('partyBody').innerHTML=parties.length?parties.map(r=>`<tr tabindex="${r.balance>0?'0':'-1'}"
        class="pickrow ${r.balance>0?'':'disabled'} ${r.id===selectedParty?'selected':''}"
        ${r.balance>0?'data-key="'+esc(r.id)+'"':''} aria-disabled="${r.balance<=0}"
        aria-selected="${r.id===selectedParty}"><td><div class="party-main">
        <span class="party-code">${esc(r.party)}</span>
        <span class="party-date">${r.partyDate.split('-').reverse().join('.')}</span></div>
        ${r.description.trim()?`<div class="party-description">${esc(r.description)}</div>`:''}
        ${r.pendingWeight>0?`<span class="stock-reserved">−${fmtStock(r.pendingWeight)} кг не подтверждено</span>`:''}</td>
        <td class="num" title="По каталогу: ${fmtStock(r.sourceBalance)} кг; не подтверждено: ${fmtStock(r.pendingWeight)} кг">${fmtStock(r.balance)}</td></tr>`).join(''):
        `<tr><td colspan="2" class="empty">${material?'Нет доступных партий':'Выберите материал в таблице выше'}</td></tr>`;
    renderInputSortHeaders();
    bindRows($('materialBody'),selectMaterialRow);
    bindRows($('partyBody'),key=>{
        if(selectedParty!==key){
            selectedParty=key;resetPlaces();resetReading('in');renderInput();
            setMessage('in',material+' · партия '+key);
        }
    });
    renderMeta();
}
function renderOutput(){const rows=sortedProducts(),quick=rows.slice(0,24),more=rows.slice(24);if(!rows.some(p=>p.id===selectedProduct))selectedProduct=null;$('productGrid').innerHTML=quick.map(p=>`<button class="product-btn ${p.id===selectedProduct?'active':''}" data-product="${p.id}" aria-pressed="${p.id===selectedProduct}"><span>${esc(p.name)}</span><span class="product-weight">Сегодня: ${fmt(sum(journal.filter(j=>j.kind==='out'&&j.stage===stageChoice.out&&j.item===p.id)))} кг</span></button>`).join('')||'<div class="empty">Нет продукции этапа</div>';$('productGrid').querySelectorAll('button').forEach(b=>b.onclick=()=>chooseProduct(b.dataset.product));$('moreProducts').hidden=!more.length;$('productMore').textContent=more.find(p=>p.id===selectedProduct)?.name||'Выбрать ещё ('+more.length+')…';$('productMore').onclick=()=>showChoices('Остальная готовая продукция',more.map(p=>({id:p.id,text:p.name})),selectedProduct,chooseProduct);$('productMore').classList.toggle('active',more.some(p=>p.id===selectedProduct));updateWeighButton('out')}
function chooseProduct(id){selectedProduct=id;resetReading('out');renderOutput();setMessage('out','Выбрано: '+sortedProducts().find(p=>p.id===id).name)}
function renderScale(kind){
    const id=scaleChoice[kind],el=$('weigh-'+kind);el.setAttribute('style',styleScale(id));
    const b=$('scale-'+kind);b.textContent=scaleName(id);b.title=getScale(id)?.label||scaleName(id);
    const display=$('reading-'+kind);display.classList.toggle('manual',canDemo(kind));
    display.setAttribute('aria-haspopup',canDemo(kind)?'dialog':'false');
    display.onclick=()=>openManual(kind);
    resetReading(kind);startPoll(kind);
}
function journalPartOptions(record){
    const bound=(stageMaterials[record.stage]||[]).find(m=>record.materialUID?m.id===record.materialUID:m.name===record.name);
    return bound?(materialPartOptionsByUID[bound.id]||[]):(materialParts[record.name]||[]).map(name=>({id:name,name}));
}
const journalFlashes=new Map();
function flashJournalRecord(id){
    const record=journal.find(j=>j.id===id);
    if(record&&record.stage===stageChoice[record.kind]&&journalItem[record.kind]&&journalItem[record.kind]!==record.name)journalItem[record.kind]='';
    const now=Date.now();
    journalFlashes.set(id,now+1800);
    for(const [key,until] of journalFlashes)if(until<=now)journalFlashes.delete(key);
    renderJournal('in');renderJournal('out');
    if(record&&record.stage===stageChoice[record.kind]){
        const row=Array.from($('journalBody-'+record.kind).querySelectorAll('tr[data-journal-id]')).find(el=>el.dataset.journalId===id);
        if(row){
            row.tabIndex=-1;
            row.focus({preventScroll:true});
            const scroll=$('journalScroll-'+record.kind);
            const bounds=scroll.getBoundingClientRect(),target=row.getBoundingClientRect();
            const header=scroll.querySelector('thead');
            const top=bounds.top+(header?header.getBoundingClientRect().height:0);
            if(target.top<top)scroll.scrollTop+=target.top-top;
            else if(target.bottom>bounds.bottom)scroll.scrollTop+=target.bottom-bounds.bottom;
        }
    }
    setTimeout(()=>{if((journalFlashes.get(id)||0)<=Date.now()){journalFlashes.delete(id);for(const row of document.querySelectorAll('tr[data-journal-id]'))if(row.dataset.journalId===id)row.classList.remove('journal-new-flash')}},1850);
}
function renderJournal(kind){const scope=journal.filter(j=>j.stage===stageChoice[kind]&&j.kind===kind).sort((a,b)=>b.created_at.localeCompare(a.created_at)||b.id.localeCompare(a.id));const planned=kind==='in'?stock.filter(r=>r.stage===stageChoice.in):sortedProducts();const names=[...new Set([...planned.map(r=>r.name),...scope.map(j=>j.name)])].sort((a,b)=>a.localeCompare(b,'ru'));if(journalItem[kind]&&!names.includes(journalItem[kind]))journalItem[kind]='';$('journalItem-'+kind).textContent=journalItem[kind]||'Вся номенклатура';$('journalItem-'+kind).classList.toggle('active',!!journalItem[kind]);$('journalItem-'+kind).onclick=()=>showChoices('Отбор номенклатуры — '+(kind==='in'?'Вход':'Выход'),[{id:'',text:'Вся номенклатура'},...names.map(n=>({id:n,text:n}))],journalItem[kind],id=>{journalItem[kind]=id;renderJournal(kind)});const rows=scope.filter(j=>!journalItem[kind]||j.name===journalItem[kind]);$('sumScope-'+kind).textContent=kind==='in'?scope.reduce((a,j)=>a+(j.action==='error'?0:Number(j.places||0)),0)+' мест, '+fmt(sum(scope))+' кг':fmt(sum(scope));$('filteredTotal-'+kind).hidden=!journalItem[kind];$('sumFiltered-'+kind).textContent=fmt(sum(rows));const allStageRows=journal.filter(j=>j.kind===kind&&(!journalItem[kind]||j.name===journalItem[kind]));$('journalCount-'+kind).textContent=kind==='in'?'Всего: '+allStageRows.reduce((a,j)=>a+(j.action==='error'?0:Number(j.places||0)),0)+' мест, '+fmt(sum(allStageRows))+' кг':'Всего: '+fmt(sum(allStageRows))+' кг';$('journalCount-'+kind).title='Итого по всем этапам за производственный день с учётом отбора номенклатуры';$('journalBody-'+kind).innerHTML=rows.length?rows.map(j=>`<tr data-journal-id="${esc(j.id)}" class="${(journalFlashes.get(j.id)||0)>Date.now()?'journal-new-flash':''}" ${j.action==='error'?'style="background:#fce8e8;color:#8b1c1c"':''}><td><span class="time-tag" style="${journalScaleStyle(j)}" title="${esc(j.scale_name||scaleName(j.scale))}">${esc(j.time)}</span><span class="delivery-tag ${esc(j.delivery)}" title="${esc(deliveryLabel(j.delivery))}">${esc(deliveryLabel(j.delivery))}</span></td><td>${kind==='in'?`<span class="journal-input-name" title="${esc(j.name)}">${esc(j.name)}</span><span class="journal-input-party" title="${esc([j.party,j.parts?.length?partSummary(j.parts,journalPartOptions(j)):'',j.action==='error'?j.error_description+' · '+j.original_action:''].filter(Boolean).join(' · '))}">${esc([j.party,j.parts?.length?partSummary(j.parts,journalPartOptions(j)):'',j.action==='error'?j.error_description+' · '+j.original_action:''].filter(Boolean).join(' · '))}</span>`:esc(j.name)}${kind!=='in'&&j.action==='error'?`<span class="record-meta">${esc(j.error_description)} · ${esc(j.party)} · ${esc(j.original_action)}</span>`:''}${kind==='out'?`<span class="record-meta journal-full-name">${esc(j.fullName||j.name)}</span>`:''}</td>${kind==='in'?`<td class="num places-cell">${esc(j.places??'—')}</td>`:''}<td class="num"><strong>${fmt(j.weight)}</strong></td><td class="journal-actions"><div class="journal-actions-group">${j.action==='error'?`<button class="retry-record" data-id="${esc(j.id)}" title="Вернуть в работу" aria-label="Вернуть в работу">↶</button>`:kind==='out'? `<button class="print-record" data-id="${esc(j.id)}" aria-label="Печать ${esc(j.name)} ${fmt(j.weight)} кг" title="Распечатать этикетку">🖨</button>` : ''}<button class="del" data-id="${esc(j.id)}" aria-label="Удалить ${esc(j.name)} ${fmt(j.weight)} кг" title="Удалить">×</button></div></td></tr>`).join(''):`<tr><td colspan="${kind==='in'?5:4}" class="empty">${journalReady?'Нет взвешиваний':''}</td></tr>`;$('journalBody-'+kind).querySelectorAll('.retry-record').forEach(b=>b.onclick=async()=>{b.disabled=true;try{await journalRequest('/api/weighings/'+encodeURIComponent(b.dataset.id)+'/retry','POST',{});await refreshJournal()}catch(e){window.alert(e.message)}finally{b.disabled=false}});$('journalBody-'+kind).querySelectorAll('.print-record').forEach(b=>b.onclick=()=>printSavedWeighing(b.dataset.id));$('journalBody-'+kind).querySelectorAll('.del').forEach(b=>b.onclick=()=>{deleteId=b.dataset.id;const j=journal.find(j=>j.id===deleteId);$('deleteText').textContent=stageName(j.stage)+' · '+(j.kind==='in'?'Вход':'Выход')+' · '+(j.kind==='in'?j.name:(j.fullName||j.name))+' · '+fmt(j.weight)+' кг'+(j.kind==='in'&&j.places?' · мест: '+j.places:'')+'.'+(j.action==='error'?(j.original_action==='create'?' Ошибочная запись будет удалена локально без отправки в 1С.':' Будет повторно отправлено исходное удаление в 1С.'):'');$('deleteDialog').showModal()})}
function setStage(kind,id){
    if(!['in','out'].includes(kind)||!stages.some(s=>s.id===id)||stageChoice[kind]===id||saveBusy[kind]||pendingCapture[kind])return;
    if(kind==='in'){
        const previous=currentStageParty();
        if(previous)rememberStageParty(previous);
        else if(journalReady)forgetStageParty();
        stageChoice.in=id;
        material=null;selectedMaterialUID=null;selectedParty=null;
        restoreStageParty();
        resetReading('in');renderInput();
        setMessage('in',selectedParty?material+' · партия '+selectedParty:'Выберите материал и партию');
    }else{
        stageChoice.out=id;selectedProduct=null;
        resetReading('out');renderOutput();
        setMessage('out','Выберите готовую продукцию');
    }
    journalItem[kind]='';persistStageChoices();
    renderStage();renderJournal(kind);
}


function selectionKey(kind){
    return JSON.stringify(kind==='in'?[stageChoice.in,selectedMaterialUID,material,selectedParty,places,partValues]:[stageChoice.out,selectedProduct]);
}
function deliveryLabel(state){
    return ({synced:'Доставлено',pending:'Не доставлено',uncertain:'Сверка 1С',conflict:'Конфликт',error:'Ошибка 1С'})[state]||'Не доставлено';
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
        let r;
        try{r=await fetch(path,options)}catch(e){
            e.journalCode='network';throw e;
        }
        let data;
        try{data=await r.json()}catch(e){
            e.journalCode=r.ok?'invalid_response':'http_error';e.httpStatus=r.status;throw e;
        }
        if(!r.ok){
            const err=new Error(data.error||'Ошибка SQLite: HTTP '+r.status);
            err.definitive=r.status>=400&&r.status<500;err.journalCode=data.error_code||'http_error';err.httpStatus=r.status;throw err;
        }
        if(r.headers?.get?.('X-ARM-Journal-Stale')==='1')data.remote_snapshot_stale=true;
        return data;
    }finally{clearTimeout(timeout)}
}
function applyCatalog(data){
    if(!data||!Array.isArray(data.stages)||!Array.isArray(data.stock)||!data.products||!data.materialParts||data.materials&&typeof data.materials!=='object')
        throw new Error('Неверный ответ справочников SQLite.');
    const signature=JSON.stringify(data);
    if(signature===catalogSignature)return false;
    stages.splice(0,stages.length,...data.stages);
    stock.splice(0,stock.length,...data.stock.map(r=>({...r,balance:Number(r.balance)})));
    products=data.products;stageMaterials=data.materials||{};materialParts=data.materialParts;materialPartOptionsByUID=data.materialPartOptionsByUID||{};
    for(const kind of ['in','out']){
        if(stageChoice[kind]&&!stages.some(s=>s.id===stageChoice[kind])){
            stageChoice[kind]='';journalItem[kind]='';
            if(kind==='in'){material=null;selectedMaterialUID=null;selectedParty=null;resetPlaces();}
            else selectedProduct=null;
            resetReading(kind);
        }
    }
    persistStageChoices();
    catalogSignature=signature;
    renderStage();
    // renderInput runs after the journal is replaced, keeping pending deductions consistent.
    return true;
}
const shownExportErrors=new Set();
function journalLoadStatus(message,detail='',error=false){
    const node=$('journalLoadStatus');
    if(!node)return;
    node.textContent=message;
    node.title=detail||message;
    node.hidden=!message;
    node.classList.toggle('error',error);
}
let journalFlight=null,journalFollowup=null;
function refreshJournal(force=true){
    if(journalFlight){
        if(!force)return journalFlight;
        if(!journalFollowup)journalFollowup=journalFlight.then(()=>{
            journalFollowup=null;
            return refreshJournal(false);
        });
        return journalFollowup;
    }
    const flight=refreshJournalOnce();
    journalFlight=flight;
    const done=()=>{if(journalFlight===flight)journalFlight=null};
    flight.then(done,done);
    return flight;
}
async function refreshJournalOnce(){
    const epoch=++journalEpoch;
    let phase='request';
    try{
        const data=await journalRequest('/api/weighings');
        if(epoch!==journalEpoch)return false;
        phase='response';
        if(typeof data.day!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(data.day)||!Array.isArray(data.records))throw new Error('Неверный ответ журнала.');
        if(!data.catalog||!Array.isArray(data.catalog.stages)||!Array.isArray(data.catalog.stock)||!data.catalog.products||!data.catalog.materialParts||data.catalog.materials&&typeof data.catalog.materials!=='object')throw new Error('Неверный ответ справочников.');
        phase='processing';
        const signature=JSON.stringify([data.day,data.records]),wasReady=journalReady;
        const previousDay=productionDay,previousStage=stageChoice.in,previousMinimum=minimumStockKg;
        const previousRef=selectedParty?stagePartyMemory.get(stageChoice.in):null;
        if(typeof data.min_stock_kg==='number'&&Number.isFinite(data.min_stock_kg)&&data.min_stock_kg>=0&&data.min_stock_kg<=1e9)minimumStockKg=data.min_stock_kg;
        const previousStageSync=JSON.stringify(stageSyncState);
        stageSyncState=data.stage_sync||null;
        const catalogChanged=applyCatalog(data.catalog);
        if(!catalogChanged&&previousStageSync!==JSON.stringify(stageSyncState))renderStage();
        const changed=signature!==journalSignature||!wasReady||catalogChanged||previousMinimum!==minimumStockKg;
        journalReady=true;
        productionDay=data.day;day=data.day.split('-').reverse().join('.');
        stamp=data.day.slice(8,10)+data.day.slice(5,7);$('today').textContent='Сегодня, '+day;
        if(changed){
            journalSignature=signature;
            journal=data.records.map(r=>({...r,weight:Number(r.weight_kg)}));
            if(previousDay!==productionDay){
                // First successful journal read restores only today's memory.
                // A new production day must not inherit yesterday's selection.
                loadStageParties(productionDay);
                material=null;selectedMaterialUID=null;selectedParty=null;resetPlaces();
                if(!previousDay)restoreStageParty();
                else resetReading('in');
            }else if(previousStage!==stageChoice.in){
                restoreStageParty();
            }else if(previousRef){
                const row=selectableStageParty(previousRef);
                if(row){
                    material=row.name;selectedMaterialUID=inputMaterialKey(row);selectedParty=row.party;
                    preserveInputParts();
                }else{
                    selectedParty=null;forgetStageParty();resetPlaces();resetReading('in');
                }
            }
            reconcileRememberedParties();
            renderInput(); // Reflect pending/uncertain/conflict weighs and confirmed 1C receipts immediately.
            renderJournal('in');renderJournal('out');renderOutput();
        }
        for(const j of journal){
            if(j.action!=='error'||!j.error_event||shownExportErrors.has(j.error_event))continue;
            shownExportErrors.add(j.error_event);
            window.alert('Ошибка 1С: '+j.error_description+'\\n'+j.name+' · '+j.party+' · '+(j.kind==='in'?'Вход':'Выход')+' · '+fmt(j.weight)+' кг');
        }
        for(const kind of ['in','out'])updateWeighButton(kind);
        if(data.remote_snapshot_stale)journalLoadStatus('Снимок журнала неактуален','Сервер пока не смог обновить общий снимок журнала.',true);
        else journalLoadStatus('');
        return true;
    }catch(e){
        if(epoch===journalEpoch){
            journalReady=false;
            const code=e.journalCode;
            const messages={snapshot_loading:'Загрузка снимка журнала…',snapshot_error:'Не удалось обновить снимок журнала',network:'Нет связи с сервером АРМ',maintenance_busy:'Выполняется обслуживание АРМ',sqlite_busy:'SQLite: база занята',sqlite_error:'SQLite: ошибка чтения',storage_error:'Ошибка локального хранилища',invalid_response:'Некорректный ответ сервера',http_error:'Ошибка получения журнала'};
            const message=messages[code]||(phase==='processing'?'Ошибка обработки данных журнала':phase==='response'?'Некорректный ответ журнала':'Ошибка получения журнала');
            journalLoadStatus(message+(productionDay?' · данные неактуальны':''),String(e.message||e)+(e.httpStatus?' (HTTP '+e.httpStatus+')':''),code!=='snapshot_loading');
            console.warn('ARM journal:',e);
            for(const kind of ['in','out'])updateWeighButton(kind);
        }
        return false;
    }
}
// Refresh current lists immediately after manual GetMaterials sync.
window.refreshArmJournal=refreshJournal;
async function printSavedWeighing(id){
    const record=journal.find(r=>r.id===id);
    if(!record)return;
    const buttons=[...document.querySelectorAll('.print-record[data-id="'+id+'"]')];
    buttons.forEach(b=>b.disabled=true);
    try{
        const result=await journalRequest('/api/weighings/'+encodeURIComponent(id)+'/print','POST',{});
        setMessage(record.kind,'Этикетка '+record.name+' отправлена на принтер '+result.printer+
            '. Подтверждение фактической печати зависит от принтера.');
    }catch(error){setMessage(record.kind,'Ошибка печати этикетки: '+error.message)}
    finally{buttons.forEach(b=>b.disabled=false)}
}
async function saveWeighing(kind){
    if(!canWeigh(kind))return;
    let entry=pendingCapture[kind];
    if(!entry){
        try{entry=readPendingCapture(kind);if(entry)pendingCapture[kind]=entry}
        catch(e){setMessage(kind,'Запись запрещена: не удалось проверить UUID в памяти браузера. '+e.message);return}
    }
    if(!entry){
        if(!selectionReady(kind))return;
        const isIn=kind==='in',r=isIn?partyRows().find(r=>r.id===selectedParty):sortedProducts().find(p=>p.id===selectedProduct);
        if(!r)return;
        const manual=canDemo(kind),id=scaleChoice[kind],weight=manual?String(manualWeights[kind]):pollState[kind].sample.weight;
        if(isIn&&Number(weight)>r.balance){setMessage(kind,'Вес превышает доступный остаток партии.');return}
        try{
            entry={selection:selectionKey(kind),payload:{
                id:requestUuid(),day:productionDay,kind,stage:stageChoice[kind],item:r.id,name:r.name,
                party:isIn?r.party:'ГП-'+stamp+'-'+stageShortId(stageChoice.out),
                scale:id,weight_kg:weight,places:isIn?places:null,
                parts:isIn&&partsFor().length>1?[...partValues]:[],
                ...(isIn&&r.materialUID&&r.batchUID?{materialUID:r.materialUID,batchUID:r.batchUID}:{})
            }};
        }catch(e){setMessage(kind,'Не удалось сформировать UUID операции.');return}
        try{persistPendingCapture(kind,entry)}
        catch(e){setMessage(kind,'Запись запрещена: не удалось сохранить UUID операции. '+e.message);return}
    }
    saveBusy[kind]=true;renderStage();updateWeighButton(kind);setMessage(kind,'Сохранение в SQLite…');
    try{
        // A successful POST is the definitive commit acknowledgment. Separate it
        // from the UI refresh: a rendering error must never trigger a UUID retry.
        let result=null, failure=null;
        try{
            result=await journalRequest('/api/weighings','POST',entry.payload);
            if(result?.id!==entry.payload.id||!result.record)
                throw new Error('Сервер вернул неполное подтверждение SQLite.');
        }catch(e){failure=e}

        if(failure){
            // The durable outbox is authoritative even after midnight or deletion.
            let checked=null;
            try{checked=await captureStatus(entry)}catch(e){console.warn('ARM capture status:',e)}
            if(checked?.committed){
                result={id:entry.payload.id,record:checked.record,recovered:true};
            }else if(checked&&failure.definitive&&!['maintenance_busy','sqlite_busy'].includes(failure.journalCode)){
                // A late initial POST might still be queued. Cancel the old UUID
                // atomically, or recover its commit if it won the transaction.
                let settled=null;
                try{settled=await journalRequest('/api/weighings/'+encodeURIComponent(entry.payload.id)+'/cancel-capture','POST',{})}
                catch(e){console.warn('ARM capture cancellation:',e)}
                if(settled?.id===entry.payload.id&&settled.committed===true&&settled.record){
                    result={id:entry.payload.id,record:settled.record,recovered:true};
                }else if(settled?.id===entry.payload.id&&settled.cancelled===true){
                    clearPendingCapture(kind,entry);
                    setMessage(kind,failure.message);
                    await refreshJournal();
                    return;
                }else{
                    setMessage(kind,'Результат записи не подтверждён. Нажмите «Повторить запись».');
                    return;
                }
            }else{
                await refreshJournal();
                const reason=String(failure.message||'Ошибка связи с сервером АРМ').slice(0,220);
                setMessage(kind,'Результат записи не подтверждён: '+reason+
                    '. Нажмите «Повторить запись» — проверится та же операция, без нового UUID.');
                return;
            }
        }
        clearPendingCapture(kind,entry);
        const record=result.record;
        let uiError=false;
        try{
            // Do not change a different selection made while POST was in flight.
            if(selectionKey(kind)===entry.selection&&scaleChoice[kind]===entry.payload.scale){
                resetReading(kind);
                if(kind==='in'){renderMeta()}
            }
        }catch(e){
            uiError=true;
            console.error('ARM: weighing saved; reset of input controls failed',e);
        }
        const refreshed=await refreshJournal();
        const seen=journal.some(r=>r.id===entry.payload.id);
        if(seen)flashJournalRecord(entry.payload.id);
        setMessage(kind,'Сохранено в SQLite: '+record.name+' · '+fmt(record.weight_kg)+' кг'+
            (kind==='in'?' · мест: '+record.places:record.barcode?' · ШК: '+record.barcode:' · GTIN не задан, ШК не сформирован')+
            (refreshed&&seen&&!uiError?'':' · обновите экран журнала (запись подтверждена SQLite)')+
             (result.printing?.queued?' · этикетка отправлена в очередь печати':
                result.printing?.error?' · ПЕЧАТЬ НЕ ВЫПОЛНЕНА: '+result.printing.error:''));
    }finally{saveBusy[kind]=false;renderStage();updateWeighButton(kind)}
}
for(const kind of ['in','out']){
    const scale=$('scale-'+kind);
    scale.onclick=()=>showChoices('Выбор весов — '+(kind==='in'?'Вход сырья':'Выход ГП'),scales.map(s=>({id:s.id,text:s.name,sub:s.label.split(' — ')[1],scale:true})),scaleChoice[kind],id=>{
        if(kind==='in'&&scaleChoice[kind]!==id)resetPlaces(true);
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
        const result=await journalRequest('/api/weighings/'+encodeURIComponent(j.id),'DELETE',{});
        $('deleteDialog').close();deleteId=null;
        const refreshed=await refreshJournal();
        setMessage(j.kind,(result.discarded?'Ошибочная запись удалена локально':j.action==='error'?'Удаление возвращено в работу':'Удаление сохранено в SQLite')+(refreshed?'':' · не удалось обновить журнал'));
    }catch(e){$('deleteText').textContent=e.definitive?e.message:'Результат удаления неизвестен. Повторите удаление той же записи.'}
    finally{deleteBusy=false;$('confirmDelete').disabled=false;$('cancelDelete').disabled=false}
};

for(const [table,columns] of [['material',[['name','materialSortName'],['balance','materialSortBalance']]],
                              ['party',[['date','partySortDate'],['balance','partySortBalance']]]]){
    for(const [key,id] of columns)$(id).onclick=()=>selectInputSort(table,key);
}

renderStage();renderInput();renderOutput();renderJournal('in');renderJournal('out');
refreshJournal(false);
restorePendingCaptures();
setInterval(()=>{if(!document.hidden&&!saveBusy.in&&!saveBusy.out&&!deleteBusy)refreshJournal(false)},3000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshJournal(false)});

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
    for(const kind of ['in','out']){
        if(!scaleSelectionInitialized||!mapped.some(s=>s.id===scaleChoice[kind])){
            if(kind==='in'&&scaleChoice[kind]!==defaults[kind])resetPlaces(true);
            scaleChoice[kind]=defaults[kind];
        }
    }
    scaleSelectionInitialized=true;
    scaleSettingsReady=true;
    for(const kind of ['in','out'])renderScale(kind);
    renderInput();renderOutput();renderJournal('in');renderJournal('out');
    for(const kind of ['in','out'])if(!pendingCapture[kind])setMessage(kind,scaleUnavailableMessage(kind)||(kind==='in'?'Выберите материал и партию':'Выберите готовую продукцию'));
}
function armSettingsUnavailable(){
    scaleSettingsReady=false;
    renderMeta();renderOutput();
    for(const kind of ['in','out']){manualWeights[kind]=null;renderScale(kind);setMessage(kind,scaleUnavailableMessage(kind))}
}
window.applyArmScaleSettings=applyArmScaleSettings;
window.armSettingsUnavailable=armSettingsUnavailable;
