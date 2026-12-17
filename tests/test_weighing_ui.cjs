const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const assert=require('node:assert/strict');
const test=require('node:test');

function fixture(arm,seed,sortStorage=new Map()){
    const nodes=new Map(),intervals=[],streams=[],timers=new Map(),http=[];let timerId=0;let productionDate='2026-12-08';let clock=1000,serial=0,failAfterCommit=false,failRecoveryGetOnce=false,unavailable=false,postCount=0,framesPaused=false;
    const records=[],readings={s1:{},s2:{}},requests=[];
    let scaleMetadata=null;
    const catalog={...seed,stock:seed.stock.map(r=>({...r,partyDate:'2026-12-'+String(8-r.age_days).padStart(2,'0')})),origin:'local_catalog'};
    function element(id){
        if(!nodes.has(id))nodes.set(id,{id,disabled:false,hidden:false,dataset:{},textContent:'',innerHTML:'',
            classList:{toggle(){},add(){},remove(){}},setAttribute(){},addEventListener(){},
            querySelectorAll(){return []},showModal(){},close(){}});
        return nodes.get(id);
    }
    const doc={getElementById:element,hidden:false,addEventListener(){}};
    const win={addEventListener(){},crypto:{randomUUID:()=>('00000000-0000-4000-8000-'+String(++serial).padStart(12,'0'))},
        localStorage:{getItem:key=>sortStorage.get(key)||null,setItem:(key,value)=>sortStorage.set(key,value)}};
    const result=(data,status=200)=>({ok:status>=200&&status<300,status,json:async()=>data});
    const fetch=async (url,options={})=>{
        http.push(url);
        if(url==='/api/workstation/scales')return result(scaleMetadata);
        if(/^\/api\/workstation\/scales\/[^/]+\/reading$/.test(url)){
            const id=decodeURIComponent(url.split('/')[4]);
            return result(readings[id]||{ok:false,message:'Весы не найдены'});
        }
        if(url==='/api/weighings'){
            if(options.method==='POST'){
                postCount++;const r=JSON.parse(options.body);requests.push(r.id);
                if(unavailable)throw new Error('network');
                const prior=records.find(x=>x.id===r.id);if(prior)return result({id:r.id,record:prior,replayed:true});
                const sample=readings[r.scale];
                if(sample.ok===true&&Number(sample.weight_kg)!==Number(r.weight_kg))return result({error:'Вес изменился'},409);
                const row={...r,created_at:'2026-12-08T12:00:00.000'+serial+'Z',time:'12:00:00',
                    scale_color:'#1b629b',scale_name:'Весы',delivery:'pending'};
                records.push(row);
                if(failAfterCommit){failAfterCommit=false;throw new Error('lost response')}
                return result({id:r.id,record:row},201);
            }
            if(unavailable)throw new Error('network');
            if(failRecoveryGetOnce){failRecoveryGetOnce=false;throw new Error('journal temporarily unavailable')}
            return result({day:productionDate,records:records.slice().reverse(),pending_operations:records.length,previous_pending:0,catalog});
        }
        if(url.startsWith('/api/weighings/')&&options.method==='DELETE'){
            const id=url.split('/').at(-1),index=records.findIndex(r=>r.id===id);
            if(index>=0)records.splice(index,1);return result({id});
        }
        throw new Error('Unexpected HTTP request '+url);
    };
    class AbortController{constructor(){this.signal={}}abort(){}}
    class EventSource{
        constructor(url){
            this.url=url;this.ids=url.split('?')[1].split('&').map(s=>decodeURIComponent(s.slice(3)));
            this.listeners={};this.closed=false;streams.push(this);
            Promise.resolve().then(()=>{if(!this.closed&&!framesPaused)this.send()});
        }
        addEventListener(name,fn){this.listeners[name]=fn}
        close(){this.closed=true}
        send(sent=100000+clock){
            this.listeners.readings?.({data:JSON.stringify({sent_ms:sent,readings:Object.fromEntries(this.ids.map(id=>[id,readings[id]]))})});
        }
        fail(){this.onerror?.()}
        restart(){this.listeners.restart?.({data:'{}'})}
    }
    const api=new Function('document','window','performance','setTimeout','clearTimeout','setInterval','AbortController','fetch','EventSource',
        arm+'\nreturn {applyArmScaleSettings,startPoll,pauseScalePolling,renderMeta,renderOutput,saveWeighing,refreshJournal,'+
        'getMaterialRows:materialRows,getPartyRows:partyRows,getInputSort:()=>inputSort,setMinStock:applyArmMinimumStock,'+
        'getSelection:()=>({stage,material,materialUID:selectedMaterialUID,party:selectedParty,places,parts:[...partValues]}),getJournal:()=>journal,selectInput:(complete=true)=>{material="Полутуша говяжья";selectedParty="ГВ-241";places=2;partValues=complete?["Перед","Зад"]:["Перед",""];renderMeta()},'+
        'chooseScale:(kind,id)=>{scaleChoice[kind]=id;renderScale(kind)},getPlaces:()=>places,getParts:()=>partValues,getPartOptions:()=>partsFor(),setPartIds:ids=>{partValues=[...ids];renderMeta()},setStage,changeParty:id=>{selectedParty=id;resetPlaces();renderInput()},changeMaterial:name=>{material=name;selectedMaterialUID=null;selectedParty=null;resetPlaces();renderInput()},chooseMaterialUID:selectMaterialRow,'+
        'selectOutput:()=>{selectedProduct="g1";renderOutput()},setManual:(kind,value)=>{manualWeights[kind]=value;updateWeighButton(kind)},selectDelete:id=>{deleteId=id}}'
    )(doc,win,{now:()=>clock},(fn,ms)=>{const id=++timerId;timers.set(id,{fn,ms});return id},id=>timers.delete(id),f=>{intervals.push(f)},AbortController,fetch,EventSource);
    function settings(source){
        scaleMetadata={scales:[{id:'s1',name:'Вход',color:'#1b629b',source},{id:'s2',name:'Выход',color:'#23734f',source}],default_scales:{in:'s1',out:'s2'}};
        api.applyArmScaleSettings(scaleMetadata);
    }
    const flush=async()=>{for(let i=0;i<20;i++)await Promise.resolve()};
    const valid=(weight='125.340',overrides={})=>({ok:true,weight_kg:weight,stable:true,freshness:'current',overload:null,valid_for_ms:1900,message:'Стабильно',...overrides});
    return {api,element,settings,flush,valid,readings,records,requests,streams,http,sortStorage,catalog,setDay:value=>{productionDate=value},advance:ms=>{clock+=ms;intervals[0]()},
        current:()=>streams.findLast(s=>!s.closed),pauseFrames:v=>{framesPaused=v},runRetry:()=>{for(const [id,t] of [...timers])if(t.ms===1000){timers.delete(id);t.fn()}},
        loseResponse:(hideRecovery=false)=>{failAfterCommit=true;failRecoveryGetOnce=hideRecovery},offline:v=>{unavailable=v},postCount:()=>postCount};
}
async function runCases(arm,assert,seed){
    let f=fixture(arm,seed);f.readings.s1=f.valid();f.readings.s2=f.valid('18.620');
    f.settings('massagateway');await f.flush();
    assert.equal(f.api.getJournal().length,0,'no seeded journal');
    assert.equal(arm.includes('journalSyncStatus'),false,'footer references removed');
    assert.equal(f.element('journalContext-in').textContent.includes('SQLite:'),false,'no routine SQLite status');
    assert.equal(f.element('placesPlus').disabled,true,'no selected batch');
    assert.equal(f.element('journalBody-in').innerHTML.includes('colspan="5"'),true,'five input columns without FullName or print');
    assert.equal(f.element('weight-in').textContent,'125.3','one decimal on input');
    assert.equal(f.element('weight-out').textContent,'18.6','one decimal on output');
    assert.equal(f.streams.length,1,'only one SSE stream for both');
    assert.equal(f.current().ids.join(','),'s1,s2');
    f.api.chooseScale('out','s1');await f.flush();
    assert.equal(f.current().ids.join(','),'s1','same physical scale deduplicated');
    assert.equal(f.element('weight-out').textContent,'125.3');
    f.api.chooseScale('out','s2');await f.flush();
    const beforePause=f.current();
    f.api.pauseScalePolling(true);assert.equal(beforePause.closed,true,'pause closes stream');
    beforePause.send();assert.equal(f.element('weight-in').textContent,'—','late event ignored');
    f.api.pauseScalePolling(false);await f.flush();
    const broken=f.current();broken.fail();
    assert.equal(broken.closed,true,'network error closes old connection');
    assert.equal(f.element('weight-in').textContent,'—','error clears weight');
    f.runRetry();await f.flush();
    assert.equal(f.element('weight-in').textContent,'125.3','reconnected');
    const buffered=f.current();f.advance(2000);buffered.send(100000+1000);
    assert.equal(f.element('weight-in').textContent,'—','buffered old event cannot extend TTL');
    f.api.startPoll();await f.flush();
    f.api.selectInput(true);
    f.api.changeParty('ГВ-242');
    assert.equal(f.api.getPlaces(),2,'keep places on batch change');
    assert.equal(f.api.getParts().join(','),',','clear parts on batch change');
    f.api.changeMaterial('Четвертина говяжья');
    assert.equal(f.api.getPlaces(),2,'keep places on material change');
    f.api.setStage('p');
    assert.equal(f.api.getPlaces(),2,'keep places on stage change');
    f.api.changeMaterial('Полутуша свиная');
    f.api.changeParty('СВ-108');
    assert.equal(f.api.getParts().join(','),',','one option does not use parts');
    assert.equal(f.element('partsBtn').hidden,true,'no part choice with one option');
    f.element('placesPlus').onclick();assert.equal(f.api.getParts().join(','),',,','no implicit single part saved');
    f.element('placesMinus').onclick();
    f.api.setStage('g');
    assert.equal(f.element('weighSave-in').disabled,true,'no selection');
    f.api.selectInput(false);assert.equal(f.element('weighSave-in').disabled,true,'incomplete parts');
    f.api.selectInput(true);assert.equal(f.element('weighSave-in').disabled,false,'stable + complete');
    f.element('placesPlus').onclick();
    assert.equal(f.api.getPlaces(),3,'plus increments');
    assert.equal(f.api.getParts().join(','),'Перед,Зад,','new place needs a part');
    assert.equal(f.element('weighSave-in').disabled,true,'new place incomplete');
    f.element('placesMinus').onclick();
    assert.equal(f.api.getPlaces(),2,'minus decrements');
    assert.equal(f.api.getParts().join(','),'Перед,Зад','remaining parts retained');
    assert.equal(f.element('weighSave-in').disabled,false,'parts complete again');
    f.element('placesMinus').onclick();
    assert.equal(f.element('placesMinus').disabled,true,'lower limit');
    f.element('placesMinus').onclick();
    assert.equal(f.api.getPlaces(),1,'cannot go below one');
    for(let i=0;i<100;i++)f.element('placesPlus').onclick();
    assert.equal(f.api.getPlaces(),99,'upper limit');
    assert.equal(f.element('placesPlus').disabled,true,'upper limit disabled');
    f.api.selectInput(true);
    await f.element('weighSave-in').onclick();
    assert.equal(f.records.length,1);assert.equal(f.api.getJournal().length,1);
    const record=f.api.getJournal()[0];
    assert.equal(record.weight,125.34);assert.equal(record.weight_kg,'125.34');assert.equal(record.scale,'s1');
    assert.equal(record.places,2);assert.equal(record.parts.join(','),'Перед,Зад');
    assert.equal(f.element('journalBody-in').innerHTML.includes('class="num places-cell">2</td>'),true,'separate places column');
    assert.equal(f.element('journalBody-in').innerHTML.includes('Мест: 2'),false,'no duplicated count');
    f.records[0].fullName='Полное наименование сырья';
    await f.api.refreshJournal();
    assert.doesNotMatch(f.element('journalBody-in').innerHTML,/Полное наименование сырья/,'FullName not displayed for incoming weighings');
    assert.doesNotMatch(f.element('journalBody-in').innerHTML,/class="print-record"/,'incoming journal has no print action');
    assert.match(f.element('journalBody-in').innerHTML,/class="del"/,'incoming journal retains delete action');
    assert.doesNotMatch(f.element('journalBody-in').innerHTML,/ГВ-241/,'lot is not displayed');
    assert.match(f.element('journalBody-in').innerHTML,/class="journal-actions-group"/);
    assert.equal(f.element('weighSave-in').disabled,true,'parts reset');
    assert.equal(f.api.getPlaces(),1,'reset places after successful save');
    f.api.selectOutput();assert.equal(f.element('weighSave-out').disabled,false);
    await f.element('weighSave-out').onclick();assert.equal(f.api.getJournal()[0].weight,18.62);
    f.records.at(-1).fullName='Полное наименование ГП';
    f.records.at(-1).barcode='(01)04601234567894(11)261214(3103)018620';
    await f.api.refreshJournal();
    assert.match(f.element('journalBody-out').innerHTML,/Полное наименование ГП/);
    assert.doesNotMatch(f.element('journalBody-out').innerHTML,/04601234567894|Партия:|ШК:/);
    assert.match(f.element('journalBody-out').innerHTML,/class="journal-actions-group"/);
    assert.match(f.element('journalBody-out').innerHTML,/class="print-record"/,'outgoing journal still prints');
    f.api.selectInput(true);
    for(const reading of [f.valid('0'),f.valid('-1'),f.valid('125',{stable:false}),f.valid('125',{stable:null}),f.valid('125',{overload:true}),f.valid('125',{valid_for_ms:0}),{ok:false,message:'Нет связи'}]){
        f.readings.s1=reading;f.api.startPoll('in');await f.flush();
        assert.equal(f.element('weighSave-in').disabled,true);
    }
    f.readings.s1=f.valid();f.api.startPoll('in');await f.flush();
    assert.equal(f.element('weighSave-in').disabled,false,'re-enabled on stable poll');
    f.advance(2000);assert.equal(f.element('weighSave-in').disabled,true,'expired');
    f.api.startPoll('in');await f.flush();
    const before=f.records.length;f.readings.s1=f.valid('126.340');
    await f.api.saveWeighing('in');assert.equal(f.records.length,before,'server rejects changed mass');
    f.api.startPoll('in');await f.flush();
    f.loseResponse(true);await f.api.saveWeighing('in');
    assert.equal(f.records.length,before+1,'server committed before lost response');
    assert.equal(f.element('weighSave-in').textContent,'Повторить запись');
    await f.api.saveWeighing('in');assert.equal(f.records.length,before+1,'same UUID retry');
    assert.equal(f.requests.at(-1),f.requests.at(-2));
    f.api.selectDelete(record.id);await f.element('confirmDelete').onclick();
    assert.equal(f.api.getJournal().some(r=>r.id===record.id),false);
    assert.equal(f.http.some(url=>url.endsWith('/reading')),false,'no regular reading HTTP');
    f=fixture(arm,seed);f.settings('demo');await f.flush();f.api.selectInput(true);
    assert.equal(f.streams.length,0,'manual requires no stream');
    assert.equal(f.element('weighSave-in').disabled,true,'manual empty');
    f.api.setManual('in',12.5);assert.equal(f.element('weighSave-in').disabled,false);
    f.offline(true);await f.api.saveWeighing('in');
    assert.equal(f.element('journalContext-in').textContent.includes('SQLite:'),true,'journal error visible without footer');
    assert.equal(f.api.getJournal().length,0,'no fabricated success');
    f.offline(false);await f.api.saveWeighing('in');assert.equal(f.api.getJournal()[0].weight,12.5);
    assert.equal(f.element('journalContext-in').textContent.includes('SQLite:'),false,'error clears on recovery');
    assert.equal(f.element('weighSave-in').disabled,true,'manual reset');
    assert.equal(f.requests.at(-1),f.requests.at(-2));
}

test('SQLite journal UI: no seeds, physical/manual save, deletion, errors and UUID replay',()=>runCases(readFileSync(join(__dirname,'../static/js/arm.js'),'utf8'),assert,require('../arm_catalog.json')));

test('1C PartOptions count controls input parts and priority ordering',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const baseline=require('../arm_catalog.json');
    const raw='4a1ea061-432c-4088-a0c2-e1b622cb51aa';
    const partA='564a4ab3-21b9-4ce8-b77a-3fe360f2a291';
    const partB='a2c9011b-1b26-44d3-805d-a5a102596eb4';
    const options=[
        {id:partB,name:'Зад',priority:20},
        {id:partA,name:'Перед',priority:10}
    ];
    const catalogWith=variants=>({...baseline,materialParts:{},materials:{
        g:[{id:raw,name:'Полутуша говяжья'},
           {id:'e19f04f4-48f8-493d-9b88-cb5fd01c8478',name:'Новое сырьё 1С'}]
    },materialPartOptionsByUID:{[raw]:variants}});
    const f=fixture(arm,catalogWith(options));f.settings('demo');await f.flush();
    assert.equal(f.element('materialBody').innerHTML.includes('Новое сырьё 1С'),false,'zero stock hidden by 20 kg minimum');
    assert.equal(f.element('materialBody').innerHTML.includes('Нет остатков'),false);
    assert.equal(f.element('materialBody').innerHTML.includes('data-key="Новое сырьё 1С"'),false);
    f.api.selectInput(true);f.api.setManual('in',12.5);
    assert.equal(f.api.getPartOptions().map(p=>p.name).join(','),'Перед,Зад','priority order');
    assert.equal(f.element('weighSave-in').disabled,true,'multiple options require per-place choices');
    f.api.setPartIds([partA,partB]);
    assert.equal(f.element('weighSave-in').disabled,false,'valid IDs allow weighing');
    await f.api.saveWeighing('in');
    assert.deepEqual(f.records[0].parts,[partA,partB],'IDs are sent rather than names');
    for(const variants of [[],[{id:partA,name:'Перед',priority:1}]]){
        const g=fixture(arm,catalogWith(variants));g.settings('demo');await g.flush();
        g.api.selectInput(true);g.api.setManual('in',12.5);
        assert.equal(g.element('partsBtn').hidden,true,'zero/one option hides part selection');
        assert.equal(g.element('weighSave-in').disabled,false,'zero/one option requires no part');
        await g.api.saveWeighing('in');
        assert.deepEqual(g.records[0].parts,[],'no implicit part stored with <=1 option');
    }
});

test('Weigh buttons display the first missing step in operator order',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const seed=require('../arm_catalog.json');
    const none=fixture(arm,{...seed,stages:[]});
    none.settings('demo');await none.flush();
    assert.equal(none.element('weighSave-in').dataset.hint,'Выберите этап');
    assert.equal(none.element('weighSave-out').dataset.hint,'Выберите этап');

    const f=fixture(arm,seed);
    f.readings.s1=f.valid('12.5',{stable:false});
    f.readings.s2=f.valid('7.5',{stable:false});
    f.settings('massagateway');await f.flush();
    const reason=kind=>f.element('weighSave-'+kind).dataset.hint;
    assert.equal(reason('in'),'Выберите номенклатуру');
    assert.equal(reason('out'),'Выберите продукцию');
    f.api.changeMaterial('Полутуша говяжья');
    assert.equal(reason('in'),'Выберите партию');
    f.api.changeParty('ГВ-241');
    assert.equal(reason('in'),'Выберите части');
    f.api.selectInput(true);
    assert.equal(reason('in'),'Стабилизация весов');
    f.api.selectOutput();
    assert.equal(reason('out'),'Стабилизация весов');
    assert.equal(f.element('weighSave-out').disabled,true);
    f.readings.s1=f.valid('12.5');f.readings.s2=f.valid('7.5');
    f.current().send();await f.flush();
    assert.equal(reason('in'),'');
    assert.equal(reason('out'),'');
    assert.equal(f.element('weighSave-in').disabled,false);
    assert.equal(f.element('weighSave-out').disabled,false);
    f.readings.s1=f.valid('12.5',{stable:false});
    f.current().send();await f.flush();
    assert.equal(reason('in'),'Стабилизация весов');
    assert.equal(reason('out'),'');
    const demo=fixture(arm,seed);demo.settings('demo');await demo.flush();
    demo.api.selectOutput();
    assert.equal(demo.element('weighSave-out').dataset.hint,'Введите массу');
    demo.api.setManual('out',4.2);
    assert.equal(demo.element('weighSave-out').dataset.hint,'');
});

// Explicitly guard the inactive-button visual contract without changing the yellow active state.
test('disabled Weigh buttons are grey and their reason subtitle stays visible',()=>{
    const css=readFileSync(join(__dirname,'../static/css/arm.css'),'utf8');
    assert.match(css,/\.weigh\s*>\s*button\.primary:disabled\s*\{[^}]*background:\s*#e5e7e5\s*;[^}]*border-color:\s*#c4c9c4\s*;[^}]*color:\s*#555d55\s*;[^}]*opacity:\s*1/);
    assert.match(css,/\.weigh\s*>\s*button\.primary:disabled\[data-hint\]:after\s*\{[^}]*content:\s*attr\(data-hint\)/);
    assert.match(css,/\.primary\s*\{background:var\(--yellow\)/);
});

test('input stock and batches work without warehouse/cell data or filters',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const seed=require('../arm_catalog.json');
    const noLocations={...seed,stock:seed.stock.map(({warehouse,cell,...record})=>record)};
    const f=fixture(arm,noLocations);
    f.settings('demo');await f.flush();

    assert.equal(arm.includes('stageFilter'),false,'no explicit stage filter');
    assert.equal(arm.includes('openSettings'),false,'no warehouse settings dialog');
    assert.equal(arm.includes('cellPairs'),false,'no warehouse-cell filtering state');
    f.api.changeMaterial('Полутуша говяжья');
    assert.match(f.element('partyBody').innerHTML,/386\.4/,'combine stock from all prior cells');
    assert.doesNotMatch(f.element('partyBody').innerHTML,/А-01|А-02|Сырьё/,'location labels absent');
    f.api.setStage('p');
    assert.equal(f.element('materialBody').innerHTML.includes('Полутуша говяжья'),false,'stage context retained without checkbox');
    assert.equal(f.element('materialBody').innerHTML.includes('Полутуша свиная'),true);

    f.api.setStage('g');f.api.selectInput(true);f.api.setManual('in',12.5);
    await f.api.saveWeighing('in');
    assert.equal(f.records.length,1);
    assert.equal(Object.hasOwn(f.records[0],'locations'),false,'new HTTP request does not require locations');
});

test('minimum raw balance filters aggregate nomenclature and each batch inclusively',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json');
    const seed={...base,stock:[
        ...base.stock,
        {stage:'g',name:'Ниже порога',party:'LOW-001',balance:'19.99',age_days:1},
        {stage:'g',name:'Ровно порог',party:'MIN-001',balance:'20',age_days:1},
        {stage:'g',name:'Два мелких',party:'TWO-001',balance:'12',age_days:2},
        {stage:'g',name:'Два мелких',party:'TWO-002',balance:'13',age_days:3},
        {stage:'g',name:'Два лота',party:'PAIR-001',balance:'18',age_days:1},
        {stage:'g',name:'Два лота',party:'PAIR-002',balance:'20',age_days:2}
    ]};
    const f=fixture(arm,seed);f.settings('demo');await f.flush();
    const names=f.api.getMaterialRows().map(x=>x.name);
    assert.ok(!names.includes('Ниже порога'),'19.99 kg is less than default 20');
    assert.ok(names.includes('Ровно порог'),'exactly 20 kg remains visible');
    assert.ok(names.includes('Два мелких'),'nomenclature total is aggregated: 12+13=25');
    assert.ok(names.includes('Два лота'),'nomenclature total is aggregated: 18+20=38');
    f.api.changeMaterial('Два лота');
    assert.deepEqual(f.api.getPartyRows().map(x=>x.party),['PAIR-002'],'18 kg batch hidden; 20 kg batch visible');
    assert.ok(!f.element('partyBody').innerHTML.includes('PAIR-001'));
    assert.ok(f.element('partyBody').innerHTML.includes('PAIR-002'));
    f.api.changeParty('PAIR-002');
    f.api.setMinStock(21);
    assert.deepEqual(f.api.getPartyRows(),[],'raising threshold hides formerly selected 20 kg batch');
    assert.equal(f.element('partyBody').innerHTML.includes('Нет доступных партий'),true);
    assert.equal(f.element('placesBtn').disabled,true,'selection invalidated when batch filtered out');
    f.api.setMinStock(0);
    assert.ok(f.api.getMaterialRows().some(x=>x.name==='Ниже порога'));
    f.api.changeMaterial('Два лота');
    assert.equal(f.api.getPartyRows().length,2,'zero threshold shows low nonzero batches');
    f.api.setMinStock(-1);
    assert.equal(f.api.getPartyRows().length,2,'invalid threshold ignored');
});

test('column heading clicks toggle ▲/▼ and sort preferences survive refresh and restart',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json');
    const saved=new Map();
    const f=fixture(arm,base,saved);f.settings('demo');await f.flush();
    assert.equal(f.element('materialSortNameArrow').textContent,'▲');
    assert.equal(f.element('partySortDateArrow').textContent,'▲');
    assert.equal(f.element('materialSortNameHeader').attrs?.sort,undefined);

    f.element('materialSortName').onclick();
    assert.equal(f.element('materialSortNameArrow').textContent,'▼');
    const names=f.api.getMaterialRows().map(r=>r.name);
    assert.deepEqual(names,[...names].sort((a,b)=>b.localeCompare(a,'ru')));
    f.element('materialSortBalance').onclick();
    assert.equal(f.element('materialSortBalanceArrow').textContent,'▲');
    assert.equal(f.element('materialSortNameArrow').textContent,'');
    assert.equal(f.api.getMaterialRows()[0].balance,94.5,'sort balance numerically, not lexically');
    f.element('materialSortBalance').onclick();
    assert.equal(f.element('materialSortBalanceArrow').textContent,'▼');
    assert.ok(Math.abs(f.api.getMaterialRows()[0].balance-632.2)<1e-8,'numeric total is approximately 632.2 kg');

    f.api.changeMaterial('Полутуша говяжья');
    f.element('partySortBalance').onclick();
    assert.equal(f.element('partySortBalanceArrow').textContent,'▲');
    assert.equal(f.api.getPartyRows()[0].party,'ГВ-242','lowest batch weight first');
    f.element('partySortBalance').onclick();
    assert.equal(f.element('partySortBalanceArrow').textContent,'▼');
    assert.equal(f.api.getPartyRows()[0].party,'ГВ-241','highest batch weight first');
    f.element('partySortDate').onclick();
    assert.equal(f.element('partySortDateArrow').textContent,'▲','new sort field defaults ascending');
    f.element('partySortDate').onclick();
    assert.equal(f.element('partySortDateArrow').textContent,'▼');

    const persisted=JSON.parse(saved.get('arm-obvalka.input-sort.v1'));
    assert.deepEqual(persisted.material,{key:'balance',direction:'desc'});
    assert.deepEqual(persisted.party,{key:'date',direction:'desc'});
    await f.api.refreshJournal();
    assert.equal(f.element('partySortDateArrow').textContent,'▼','sort survives catalog refresh');

    const reopened=fixture(arm,base,saved);reopened.settings('demo');await reopened.flush();
    assert.equal(reopened.element('materialSortBalanceArrow').textContent,'▼');
    assert.equal(reopened.element('partySortDateArrow').textContent,'▼');
    assert.ok(Math.abs(reopened.api.getMaterialRows()[0].balance-632.2)<1e-8,'numeric sorting persists after restart');
    assert.deepEqual(reopened.api.getInputSort().material,{key:'balance',direction:'desc'});
});


test('pending journal weighings reduce displayed material and batch stock without applying minimum to net',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json');
    const f=fixture(arm,base);f.settings('demo');await f.flush();

    f.api.changeMaterial('Полутуша говяжья');
    f.api.changeParty('ГВ-242');
    const sourceBatch=f.api.getPartyRows().find(x=>x.id==='ГВ-242');
    const sourceMaterial=f.api.getMaterialRows().find(x=>x.name==='Полутуша говяжья');
    assert.equal(sourceBatch.balance,245.8);
    assert.ok(Math.abs(sourceMaterial.balance-632.2)<1e-8);

    const row=(id,changes={})=>({
        id,kind:'in',stage:'g',name:'Полутуша говяжья',
        party:'ГВ-242',item:'ГВ-242',weight_kg:'230',
        created_at:'2026-12-08T12:01:00Z',time:'12:01:00',
        scale:'s1',scale_name:'Вход',scale_color:'#1b629b',
        parts:[],places:1,delivery:'pending',...changes
    });
    f.records.push(row('pending-a'));
    await f.api.refreshJournal();
    let batch=f.api.getPartyRows().find(x=>x.party==='ГВ-242');
    let material=f.api.getMaterialRows().find(x=>x.name==='Полутуша говяжья');
    assert.equal(batch.sourceBalance,245.8,'threshold uses original stock snapshot');
    assert.ok(Math.abs(batch.balance-15.8)<1e-8,'displayed balance is less than 20 but not hidden');
    assert.ok(Math.abs(material.balance-402.2)<1e-8,'material total deducts same pending operation');
    assert.match(f.element('partyBody').innerHTML,/data-key="ГВ-242"/,'batch remains selectable at 15.8 kg');
    assert.match(f.element('partyBody').innerHTML,/15\.8/);
    assert.equal(f.element('placesBtn').disabled,false,'selection remains valid below minimum');
    await f.api.refreshJournal();
    assert.ok(Math.abs(f.api.getPartyRows().find(x=>x.party==='ГВ-242').balance-15.8)<1e-8,
        'repeated GET must not deduct an operation twice');

    // Confirmed, outbound and other-stage operations do not reduce input stock.
    f.records.push(row('delivered-a',{delivery:'synced',weight_kg:'9'}));
    f.records.push(row('output-a',{kind:'out',item:'g1',delivery:'pending',weight_kg:'7'}));
    f.records.push(row('other-stage',{stage:'p',delivery:'pending',weight_kg:'4'}));
    await f.api.refreshJournal();
    assert.ok(Math.abs(f.api.getPartyRows().find(x=>x.party==='ГВ-242').balance-15.8)<1e-8);

    f.records[0].delivery='uncertain';
    await f.api.refreshJournal();
    assert.ok(Math.abs(f.api.getPartyRows().find(x=>x.party==='ГВ-242').balance-15.8)<1e-8,
        'uncertain receipt remains reserved');
    f.records[0].delivery='conflict';
    await f.api.refreshJournal();
    assert.ok(Math.abs(f.api.getPartyRows().find(x=>x.party==='ГВ-242').balance-15.8)<1e-8,
        'conflict remains unacknowledged');

    f.records[0].delivery='synced';
    await f.api.refreshJournal();
    assert.equal(f.api.getPartyRows().find(x=>x.party==='ГВ-242').balance,245.8,
        'server receipt stops local subtraction and avoids repeat stock decrement');
    assert.ok(Math.abs(f.api.getMaterialRows().find(x=>x.name==='Полутуша говяжья').balance-632.2)<1e-8);
});

test('exhausted pending raw stock is visible but cannot be selected or weighed',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json');
    const f=fixture(arm,base);f.settings('demo');await f.flush();
    f.api.changeMaterial('Полутуша говяжья');
    f.api.changeParty('ГВ-242');
    f.records.push({
        id:'overdraw',kind:'in',stage:'g',name:'Полутуша говяжья',party:'ГВ-242',
        item:'ГВ-242',weight_kg:'250',created_at:'2026-12-08T12:01:00Z',
        time:'12:01:00',scale:'s1',parts:[],places:1,delivery:'pending'
    });
    await f.api.refreshJournal();
    const party=f.api.getPartyRows().find(x=>x.party==='ГВ-242');
    assert.equal(party.sourceBalance,245.8);
    assert.ok(Math.abs(party.balance+4.2)<1e-8,'negative calculated balance is not silently hidden');
    assert.match(f.element('partyBody').innerHTML,/ГВ-242/);
    assert.match(f.element('partyBody').innerHTML,/aria-disabled="true"/);
    assert.doesNotMatch(f.element('partyBody').innerHTML,/data-key="ГВ-242"/);
    assert.equal(f.element('placesBtn').disabled,true,'previously selected batch is invalidated');

    // Material's own original stock can exceed the threshold even if its net is exhausted.
    const extra={...base,stock:[{stage:'g',name:'Условное сырьё',
        party:'TEST-001',balance:'22',age_days:1}]};
    const g=fixture(arm,extra);g.settings('demo');await g.flush();
    g.records.push({
        id:'overdraw-2',kind:'in',stage:'g',name:'Условное сырьё',
        party:'TEST-001',item:'TEST-001',weight_kg:'23',
        created_at:'2026-12-08T12:01:00Z',time:'12:01:00',
        scale:'s1',parts:[],places:1,delivery:'pending'
    });
    await g.api.refreshJournal();
    const material=g.api.getMaterialRows().find(x=>x.name==='Условное сырьё');
    assert.equal(material.sourceBalance,22);
    assert.equal(material.balance,-1);
    assert.match(g.element('materialBody').innerHTML,/Условное сырьё/);
    assert.doesNotMatch(g.element('materialBody').innerHTML,/data-key="Условное сырьё"/);
    assert.equal(g.element('weighSave-in').disabled,true);
});

test('saving and deleting a pending weighing recalculates both table balances',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json');
    const f=fixture(arm,base);f.settings('demo');await f.flush();
    f.api.selectInput(true);
    f.api.setManual('in',12.5);
    const before=f.api.getPartyRows().find(r=>r.party==='ГВ-241').balance;
    const beforeMaterial=f.api.getMaterialRows().find(r=>r.name==='Полутуша говяжья').balance;
    await f.api.saveWeighing('in');
    assert.equal(f.records.length,1);
    assert.equal(f.records[0].delivery,'pending');
    assert.ok(Math.abs(f.api.getPartyRows().find(r=>r.party==='ГВ-241').balance-(before-12.5))<1e-8);
    assert.ok(Math.abs(f.api.getMaterialRows().find(r=>r.name==='Полутуша говяжья').balance-(beforeMaterial-12.5))<1e-8);
    f.api.selectDelete(f.records[0].id);
    await f.element('confirmDelete').onclick();
    assert.ok(Math.abs(f.api.getPartyRows().find(r=>r.party==='ГВ-241').balance-before)<1e-8,
        'deleted weighing is not in journal and must no longer reserve weight');
});

test('incoming stock headers are short and strictly single-line',()=>{
    const html=readFileSync(join(__dirname,'../templates/index.html'),'utf8');
    const css=readFileSync(join(__dirname,'../static/css/workstation.css'),'utf8');
    assert.doesNotMatch(html,/<span>Остаток, кг<\/span>/);
    assert.equal((html.match(/<span>Остаток<\/span>/g)||[]).length,2);
    assert.match(css,/\.material-table thead th, \.party-table thead th \{ white-space:nowrap; \}/);
    assert.match(css,/\.input-sort-btn\s*\{[^}]*white-space:nowrap; flex-wrap:nowrap;/);
    assert.match(css,/\.input-sort-btn > span:first-child\s*\{[^}]*text-overflow:ellipsis; white-space:nowrap;/);
});

test('lost POST response automatically recovers committed UUID from journal',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const seed=require('../arm_catalog.json');
    const f=fixture(arm,seed);
    f.settings('demo');await f.flush();
    f.api.selectInput(true);
    f.api.setManual('in',5.5);
    f.loseResponse();
    await f.api.saveWeighing('in');
    assert.equal(f.records.length,1);
    assert.equal(f.api.getJournal().length,1,'committed result is loaded from GET');
    assert.equal(f.element('weighSave-in').textContent,'Взвесить','does not ask for a retry of the confirmed UUID');
    assert.match(f.element('message-in').textContent,/Сохранено в SQLite/);
    assert.equal(f.postCount(),1,'does not create a duplicate write on recovery');
});

test('server-side 503 is shown as a concrete cause and retains the original UUID for safe retry',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const seed=require('../arm_catalog.json');
    const f=fixture(arm,seed);
    f.settings('demo');await f.flush();
    f.api.selectInput(true);
    f.api.setManual('in',8);
    f.offline(true);
    await f.api.saveWeighing('in');
    assert.equal(f.records.length,0);
    assert.equal(f.element('weighSave-in').textContent,'Повторить запись');
    assert.match(f.element('message-in').textContent,/Результат записи не подтверждён: network/);
    assert.match(f.element('message-in').textContent,/без нового UUID/);
    f.offline(false);
    await f.api.saveWeighing('in');
    assert.equal(f.records.length,1);
    assert.equal(f.requests.at(-1),f.requests.at(-2),'retry uses original UUID');
});


test('shared batch UID deducts all unconfirmed weighs when switching stages',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json');
    const uid='b06a1709-c2fb-4e52-ad87-f6db9a1a6b9a';
    const rawUID='4a1ea061-432c-4088-a0c2-e1b622cb51aa';
    const seed={...base,stock:[
        {stage:'g',name:'Общее сырьё',party:'ОБ-001',batchUID:uid,
         materialUID:rawUID,balance:'40',age_days:1},
        {stage:'p',name:'Общее сырьё',party:'ОБ-001',batchUID:uid,
         materialUID:rawUID,balance:'40',age_days:1}
    ]};
    const f=fixture(arm,seed);
    f.settings('demo');await f.flush();
    const record=(id,stage,weight,delivery='pending')=>({
        id,stage,kind:'in',name:'Общее сырьё',party:'ОБ-001',
        batchUID:uid,materialUID:rawUID,weight_kg:String(weight),delivery,
        created_at:'2026-12-08T12:00:00Z',time:'12:00:00',scale:'s1',
        parts:[],places:1
    });
    const partyBalance=()=>{
        f.api.changeMaterial('Общее сырьё');
        return f.api.getPartyRows().find(x=>x.party==='ОБ-001');
    };
    assert.equal(partyBalance().balance,40);
    f.records.push(record('one','g',12));
    await f.api.refreshJournal();
    assert.equal(partyBalance().balance,28);
    assert.equal(f.api.getMaterialRows().find(x=>x.name==='Общее сырьё').balance,28);

    f.api.setStage('p');
    assert.equal(partyBalance().balance,28,'stage B sees same residual of a shared UID');
    assert.equal(f.api.getMaterialRows().find(x=>x.name==='Общее сырьё').balance,28);

    f.records.push(record('two','p',9));
    await f.api.refreshJournal();
    assert.equal(partyBalance().balance,19,'net below default 20 stays visible because source is 40');
    f.api.setStage('g');
    assert.equal(partyBalance().balance,19,'B pending weight reduces A on same UID');
    assert.equal(f.api.getMaterialRows().find(x=>x.name==='Общее сырьё').balance,19);
    assert.equal(f.api.getPartyRows().length,1);

    f.records[0].delivery='synced';
    await f.api.refreshJournal();
    assert.equal(partyBalance().balance,31);
    f.api.setStage('p');
    assert.equal(partyBalance().balance,31,'both stages update after confirmation');
    f.records.pop();
    await f.api.refreshJournal();
    assert.equal(partyBalance().balance,40,'deletion releases shared batch weight');
});


test('material totals stay separate for identical names with different 1C UIDs',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json');
    const first='5ecfc3e4-4860-4c3b-a8c0-366cf871a125';
    const second='0a8f3bf5-750e-4e31-b1cb-0e22e7349125';
    const seed={...base,stock:[
        {stage:'g',name:'Сырьё одного наименования',materialUID:first,
         party:'Партия A',batchUID:'7e8d5be9-dcd8-4543-961f-578d79a323d0',balance:'80',age_days:1},
        {stage:'g',name:'Сырьё одного наименования',materialUID:second,
         party:'Партия B',batchUID:'fa247ab5-75a0-4a2d-b95b-801a4c273fd1',balance:'50',age_days:1}
    ]};
    const f=fixture(arm,seed);f.settings('demo');await f.flush();
    const before=f.api.getMaterialRows();
    assert.equal(before.length,2,'distinct nomenclature UIDs may share a display name');
    assert.deepEqual(new Set(before.map(x=>x.id)),new Set([first,second]));
    assert.deepEqual(before.map(x=>x.balance).sort((a,b)=>a-b),[50,80]);

    f.records.push({
        id:'weigh-first',kind:'in',stage:'g',name:'Сырьё одного наименования',
        materialUID:first,batchUID:seed.stock[0].batchUID,party:'Партия A',
        weight_kg:'13.25',delivery:'pending',created_at:'2026-12-08T12:00:00Z',
        time:'12:00:00',scale:'s1',parts:[],places:1
    });
    await f.api.refreshJournal();
    const current=f.api.getMaterialRows();
    assert.equal(current.find(x=>x.id===first).balance,66.75,
        'only the matching nomenclature loses the pending amount');
    assert.equal(current.find(x=>x.id===second).balance,50,
        'same label but unrelated UID is untouched');
    assert.match(f.element('materialBody').innerHTML,/66\.75/,
        'actual net balance is visibly rendered with at least 0.01 kg precision');

    f.api.chooseMaterialUID(second);
    f.api.changeParty('Партия B');
    f.api.setManual('in',7.5);
    await f.api.saveWeighing('in');
    const saved=f.records.find(x=>x.id!=='weigh-first');
    assert.ok(saved,'saved the exact second material and batch');
    assert.equal(saved.materialUID,second);
    assert.equal(saved.batchUID,seed.stock[1].batchUID);
    assert.equal(saved.party,'Партия B');
    const afterSave=f.api.getMaterialRows();
    assert.equal(afterSave.find(x=>x.id===second).balance,42.5);
    assert.equal(afterSave.find(x=>x.id===first).balance,66.75);
});

test('same batch UID replicated in a stage is counted only once in material and party',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json');
    const uid='7e8d5be9-dcd8-4543-961f-578d79a323d0';
    const seed={...base,stock:[
        {stage:'g',name:'Контрольный материал',materialUID:'source-1',
         party:'П-01',batchUID:uid,balance:'40',age_days:1},
        {stage:'g',name:'Контрольный материал',materialUID:'source-1',
         party:'П-01',batchUID:uid,balance:'40',age_days:1}
    ]};
    const f=fixture(arm,seed);f.settings('demo');await f.flush();
    assert.equal(f.api.getMaterialRows().find(x=>x.name==='Контрольный материал').balance,40);
    f.records.push({id:'once',kind:'in',stage:'g',name:'Контрольный материал',
        materialUID:'source-1',party:'П-01',batchUID:uid,delivery:'pending',
        weight_kg:'7.25',created_at:'2026-12-08T12:00:00Z'});
    await f.api.refreshJournal();
    const entry=f.api.getMaterialRows().find(x=>x.name==='Контрольный материал');
    assert.equal(entry.sourceBalance,40);
    assert.equal(entry.balance,32.75,'does not double count replicated catalog UID');
});

test('small pending weighings visibly change both material and party balances',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json');
    const uid='7e8d5be9-dcd8-4543-961f-578d79a323d0';
    const rawUID='5ecfc3e4-4860-4c3b-a8c0-366cf871a125';
    const seed={...base,stock:[{stage:'g',name:'Вес малой партии',
        materialUID:rawUID,batchUID:uid,party:'П-01',balance:'26',age_days:1}]};
    const f=fixture(arm,seed);f.settings('demo');await f.flush();
    f.api.changeMaterial('Вес малой партии');
    f.records.push({id:'small',kind:'in',stage:'g',name:'Вес малой партии',
        materialUID:rawUID,batchUID:uid,party:'П-01',weight_kg:'0.05',
        delivery:'pending',created_at:'2026-12-08T12:00:00Z'});
    await f.api.refreshJournal();
    assert.equal(f.api.getMaterialRows()[0].balance,25.95);
    assert.equal(f.api.getPartyRows()[0].balance,25.95);
    assert.match(f.element('materialBody').innerHTML,/25\.95/);
    assert.match(f.element('partyBody').innerHTML,/25\.95/);
});


test('daily stage selection prefers common batch UID then remembered stage batch and preserves valid parts',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json');
    const common='batch-common',first='batch-first',second='batch-second';
    const raw='raw-common',raw2='raw-other';
    const stock=[
        {stage:'g',name:'Общее сырьё',party:'ОБ-001',batchUID:common,materialUID:raw,balance:'40',age_days:1},
        {stage:'p',name:'Общее сырьё',party:'ОБ-001',batchUID:common,materialUID:raw,balance:'40',age_days:1},
        {stage:'g',name:'Первое сырьё',party:'Одинаковое имя',batchUID:first,materialUID:raw2,balance:'70',age_days:1},
        {stage:'p',name:'Второе сырьё',party:'Одинаковое имя',batchUID:second,materialUID:'raw-second',balance:'80',age_days:1}
    ];
    const opts=[{id:'front',name:'Перед',priority:1},{id:'rear',name:'Зад',priority:2}];
    const seed={...base,stock,materials:{g:[{id:raw,name:'Общее сырьё'},{id:raw2,name:'Первое сырьё'}],
        p:[{id:raw,name:'Общее сырьё'},{id:'raw-second',name:'Второе сырьё'}]},
        materialPartOptionsByUID:{[raw]:opts,[raw2]:opts,'raw-second':[opts[0],{id:'other',name:'Другая',priority:2}]}};
    const storage=new Map();
    const f=fixture(arm,seed,storage);f.settings('demo');await f.flush();
    const selection=()=>f.api.getSelection();
    const choose=(uid,party)=>{f.api.chooseMaterialUID(uid);f.api.changeParty(party);};
    choose(raw2,'Одинаковое имя');
    f.api.setStage('p');
    assert.equal(selection().party,null,'matching display name with a different UID does not transfer');
    choose('raw-second','Одинаковое имя');
    f.api.setStage('g');
    assert.equal(selection().materialUID,raw2,'restores G remembered selection');
    choose(raw,'ОБ-001');
    f.element('placesPlus').onclick();
    f.api.setPartIds(['front','rear']);
    f.api.setStage('p');
    assert.equal(selection().materialUID,raw,'shared UID overrides P remembered party');
    assert.equal(selection().party,'ОБ-001');
    assert.equal(selection().places,2);
    assert.deepEqual(selection().parts,['front','rear']);
    f.api.setStage('g');
    assert.deepEqual(selection().parts,['front','rear']);
    choose(raw2,'Одинаковое имя');
    f.api.setPartIds(['front','rear']);
    f.api.setStage('p');
    assert.equal(selection().party,'ОБ-001','P memory now points to shared party');
    choose('raw-second','Одинаковое имя');
    f.api.setPartIds(['front','other']);
    f.api.setStage('g');
    assert.equal(selection().materialUID,raw2);
    assert.deepEqual(selection().parts,['front',''],'only compatible part IDs survive');
    // Reopening the browser on the same production day restores the remembered G batch.
    const reopened=fixture(arm,seed,storage);reopened.settings('demo');await reopened.flush();
    assert.equal(reopened.api.getSelection().materialUID,raw2);
    assert.equal(reopened.api.getSelection().party,'Одинаковое имя');
    reopened.api.setStage('p');
    assert.equal(reopened.api.getSelection().materialUID,'raw-second');
    assert.equal(reopened.api.getSelection().party,'Одинаковое имя');
    // A new server production date clears the selections, regardless of PC date.
    reopened.setDay('2026-12-09');
    await reopened.api.refreshJournal();
    assert.equal(reopened.api.getSelection().party,null);
    reopened.api.setStage('g');
    assert.equal(reopened.api.getSelection().party,null);
});

test('batch selection clears when filtered, exhausted or absent and does not resurrect',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const base=require('../arm_catalog.json'),raw='raw-shared';
    const seed={...base,stock:[
        {stage:'g',name:'Сырьё',party:'Малая',batchUID:'small',materialUID:raw,balance:'30',age_days:1},
        {stage:'g',name:'Сырьё',party:'Большая',batchUID:'large',materialUID:raw,balance:'90',age_days:1},
        {stage:'p',name:'Сырьё',party:'Малая',batchUID:'small',materialUID:raw,balance:'30',age_days:1},
        {stage:'p',name:'Сырьё',party:'Большая',batchUID:'large',materialUID:raw,balance:'90',age_days:1}
    ],materials:{g:[{id:raw,name:'Сырьё'}],p:[{id:raw,name:'Сырьё'}]}};
    const f=fixture(arm,seed);f.settings('demo');await f.flush();
    const choose=party=>{f.api.chooseMaterialUID(raw);f.api.changeParty(party);};
    choose('Малая');f.api.setStage('p');
    assert.equal(f.api.getSelection().party,'Малая');
    f.api.setMinStock(40);
    assert.equal(f.api.getSelection().party,null);
    assert.equal(f.api.getSelection().materialUID,raw,'keep valid nomenclature');
    f.api.setMinStock(20);f.api.setStage('g');
    assert.equal(f.api.getSelection().party,null,'filtered inactive memory removed as well');
    choose('Малая');
    f.records.push({id:'pending',kind:'in',stage:'p',name:'Сырьё',party:'Малая',batchUID:'small',
        materialUID:raw,weight_kg:'30',delivery:'pending',created_at:'2026-12-08T12:00:00Z',
        time:'12:00:00',scale:'s1',parts:[],places:1});
    await f.api.refreshJournal();
    assert.equal(f.api.getSelection().party,null);
    assert.equal(f.api.getSelection().materialUID,raw);
    f.records.pop();await f.api.refreshJournal();
    assert.equal(f.api.getSelection().party,null,'an exhausted selection is not resurrected');
    choose('Большая');
    f.catalog.stock=f.catalog.stock.filter(r=>r.batchUID!=='large');
    await f.api.refreshJournal();
    assert.equal(f.api.getSelection().party,null);
    assert.equal(f.api.getSelection().materialUID,raw);
});

test('planned SSE lifetime rollover is seamless and preserves only still-fresh samples',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const seed=require('../arm_catalog.json');
    const f=fixture(arm,seed);
    f.readings.s1=f.valid();f.readings.s2=f.valid('18.620');
    f.settings('massagateway');await f.flush();
    const previous=f.current();
    assert.equal(f.element('weight-in').textContent,'125.3');
    previous.restart();
    assert.equal(previous.closed,true);
    assert.equal(f.element('weight-in').textContent,'125.3',
        'planned handoff must not blank still-valid weight');
    assert.doesNotMatch(f.element('reading-status-in').textContent,/Нет связи/);
    await f.flush();
    assert.ok(f.current()&&!f.current().closed,'new SSE started');
    f.advance(2000);
    assert.equal(f.element('weight-in').textContent,'—','weight expires without fresh data');
});

test('Windows SSE outage falls back to safe REST scale snapshots',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const seed=require('../arm_catalog.json');
    const f=fixture(arm,seed);
    f.pauseFrames(true);
    f.readings.s1=f.valid();f.readings.s2=f.valid('18.620');
    f.settings('massagateway');await f.flush();
    for(let i=0;i<7;i++){
        const stream=f.current();
        assert.ok(stream,'SSE expected before fallback attempt '+i);
        stream.fail();
        assert.equal(stream.closed,true);
        if(i===0){
            assert.equal(f.element('weight-in').textContent,'—',
                'do not authorize weighing from a disconnected stream');
            assert.match(f.element('reading-status-in').textContent,/Восстановление соединения/);
        }
        if(i<6){f.advance(1000);f.runRetry();await f.flush()}
    }
    await f.flush();
    assert.equal(f.current(),undefined,'broken SSE replaced by HTTP polling');
    assert.equal(f.element('weight-in').textContent,'125.3',
        'HTTP fallback uses the same server-side live reading');
    assert.ok(f.http.includes('/api/workstation/scales/s1/reading'));
    assert.ok(f.http.includes('/api/workstation/scales/s2/reading'));
    f.advance(2000);
    assert.equal(f.element('weight-in').textContent,'—',
        'REST fallback still respects the original sample TTL');
});


test('compact Windows scale indicators keep a readable weight with kg inline',()=>{
    const html=readFileSync(join(__dirname,'../templates/index.html'),'utf8');
    const css=readFileSync(join(__dirname,'../static/css/workstation.css'),'utf8');
    const baseCss=readFileSync(join(__dirname,'../static/css/arm.css'),'utf8');
    // Both directions and manual mode share a two-line weight + status display.
    for(const direction of ['in','out']){
        const marker='class="display reading-display" id="reading-'+direction+'"';
        const start=html.indexOf(marker);
        assert.ok(start>=0);
        const end=html.indexOf('</button>',start);
        const display=html.slice(start,end);
        assert.match(display,new RegExp('class="weight-number" id="weight-'+direction+'"'));
        assert.match(display,/class="display-unit" aria-hidden="true">кг<\/span>/);
        assert.match(display,new RegExp('class="reading-status" id="reading-status-'+direction+'"'));
        assert.doesNotMatch(display,/class="display-label"/,'top header removed');
        assert.match(html,new RegExp('class="scale-field"><button class="scale-select scale-button" id="scale-'+direction+'"'),
            'scale selector remains available without a visible caption');
        const selectorStart=html.indexOf('<label class="scale-field">',html.indexOf('id="weigh-'+direction+'"'));
        assert.ok(selectorStart>=0);
        const selectorEnd=html.indexOf('</label>',selectorStart);
        assert.doesNotMatch(html.slice(selectorStart,selectorEnd),/class="lbl">Весы/,'no Весы caption in either panel');
    }
    const js=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    assert.doesNotMatch(js,/\$\('reading-label-'\+kind\)/,'manual and physical modes do not insert header');
    const rule=selector=>{
        const start=css.lastIndexOf(selector+' {');
        assert.ok(start>=0,'missing style '+selector);
        const end=css.indexOf('}',start);
        return css.slice(start,end+1);
    };
    assert.match(baseCss,/\.display\{[^}]*height:(?:56|60|64)px/,'legacy small height exists');
    const display=rule('.weigh > .display.reading-display');
    assert.match(display,/min-width:\s*0/,'indicator remains responsive');
    const weighButton=css.match(/\.weigh > \.display\.reading-display,\s*\.weigh > button\.primary\s*\{([^}]+)\}/)?.[1];
    assert.ok(weighButton,'shared height rule for indicator and weigh button exists');
    assert.match(weighButton,/\bheight:\s*auto;/,'both controls can grow with long status');
    const size=weighButton.match(/\bmin-height:\s*(\d+)px;/);
    assert.equal(Number(size?.[1]),64,
        'indicator and Weigh use the same 64px minimum');
    assert.match(weighButton,/align-self:\s*stretch/,'both controls fill the same row');
    const label=rule('.weigh > .scale-field');
    assert.match(label,/align-self:\s*stretch/,'scale selector container shares the grid-row height');
    const selector=rule('.weigh > .scale-field > .scale-select');
    assert.match(selector,/flex:\s*1 1 auto/,'selector fills the available row');
    assert.match(selector,/min-height:\s*64px/,'selector matches the indicator and Weigh action');
    const value=rule('.weigh > .reading-display > .display-value');
    assert.match(value,/\bline-height:\s*1\.15/,'fit the glyph line within shared 64px row');
    assert.match(value,/font-size:\s*clamp\(25px,\s*2vw,\s*30px\)/,
        'keep Windows-safe large digits without inflating row');
    assert.match(value,/\bwhite-space:\s*nowrap/,'negative weight is a single line');
    const child=css.match(/\.weigh > \.reading-display > \.display-value,\s*\.weigh > \.reading-display > \.reading-status\s*\{([^}]+)\}/);
    assert.ok(child,'all three display lines use the same nonshrinking flex rule');
    assert.match(child[1],/\bflex:\s*0 0 auto/,'no clipping caused by flex shrink');
    const digits=rule('.weigh > .reading-display > .display-value > .weight-number');
    assert.match(digits,/font-size:\s*inherit/,'weight digits retain the large base font');
    const unit=rule('.weigh > .reading-display > .display-value > .display-unit');
    assert.match(unit,/font-size:\s*13px/,'kg is small next to digits');
    assert.match(unit,/margin-left:\s*5px/);
    const status=rule('.weigh > .reading-display > .reading-status');
    assert.match(status,/\bline-height:\s*1\.[2-9]/);
    assert.match(status,/\boverflow-wrap:\s*anywhere/,'error text can wrap safely');
});


test('scale selection survives settings refresh and resets only on new page or removed scale',async()=>{
    const arm=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const seed=require('../arm_catalog.json');
    const f=fixture(arm,seed);
    f.settings('demo');await f.flush();
    assert.equal(f.element('scale-in').textContent,'Вход');
    assert.equal(f.element('scale-out').textContent,'Выход');
    f.api.chooseScale('in','s2');
    f.api.chooseScale('out','s1');
    f.settings('demo');await f.flush();
    assert.equal(f.element('scale-in').textContent,'Выход');
    assert.equal(f.element('scale-out').textContent,'Вход');
    f.api.applyArmScaleSettings({scales:[{id:'s1',name:'Вход',color:'#1b629b',source:'demo'}],default_scales:{in:'s1',out:'s1'}});
    assert.equal(f.element('scale-in').textContent,'Вход');
    const fresh=fixture(arm,seed);
    fresh.settings('demo');await fresh.flush();
    assert.equal(fresh.element('scale-in').textContent,'Вход');
    assert.equal(fresh.element('scale-out').textContent,'Выход');
});
