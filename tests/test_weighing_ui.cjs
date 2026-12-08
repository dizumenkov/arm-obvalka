const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const assert=require('node:assert/strict');
const test=require('node:test');

function fixture(arm,seed){
    const nodes=new Map(),intervals=[];let clock=1000,serial=0,failAfterCommit=false,unavailable=false,postCount=0;
    const records=[],readings={s1:{},s2:{}},requests=[];
    const catalog={...seed,stock:seed.stock.map(r=>({...r,partyDate:'2026-12-'+String(8-r.age_days).padStart(2,'0')})),origin:'local_catalog'};
    function element(id){
        if(!nodes.has(id))nodes.set(id,{id,disabled:false,hidden:false,dataset:{},textContent:'',innerHTML:'',
            classList:{toggle(){},add(){},remove(){}},setAttribute(){},addEventListener(){},
            querySelectorAll(){return []},showModal(){},close(){}});
        return nodes.get(id);
    }
    const doc={getElementById:element,hidden:false,addEventListener(){}};
    const win={crypto:{randomUUID:()=>('00000000-0000-4000-8000-'+String(++serial).padStart(12,'0'))}};
    const result=(data,status=200)=>({ok:status>=200&&status<300,status,json:async()=>data});
    const fetch=async (url,options={})=>{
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
            return result({day:'2026-12-08',records:records.slice().reverse(),pending_operations:records.length,previous_pending:0,catalog});
        }
        if(url.startsWith('/api/weighings/')&&options.method==='DELETE'){
            const id=url.split('/').at(-1),index=records.findIndex(r=>r.id===id);
            if(index>=0)records.splice(index,1);return result({id});
        }
        return result(readings[url.split('/').at(-2)]);
    };
    class AbortController{constructor(){this.signal={}}abort(){}}
    const api=new Function('document','window','performance','setTimeout','clearTimeout','setInterval','AbortController','fetch',
        arm+'\nreturn {applyArmScaleSettings,startPoll,pauseScalePolling,renderMeta,renderOutput,saveWeighing,refreshJournal,'+
        'getJournal:()=>journal,selectInput:(complete=true)=>{material="Полутуша говяжья";selectedParty="ГВ-241";places=2;partValues=complete?["Перед","Зад"]:["Перед",""];renderMeta()},'+
        'getPlaces:()=>places,getParts:()=>partValues,setStage,changeParty:id=>{selectedParty=id;resetPlaces();renderInput()},changeMaterial:name=>{material=name;selectedParty=null;resetPlaces();renderInput()},'+
        'selectOutput:()=>{selectedProduct="g1";renderOutput()},setManual:(kind,value)=>{manualWeights[kind]=value;updateWeighButton(kind)},selectDelete:id=>{deleteId=id}}'
    )(doc,win,{now:()=>clock},()=>1,()=>{},f=>{intervals.push(f)},AbortController,fetch);
    function settings(source){
        api.applyArmScaleSettings({scales:[{id:'s1',name:'Вход',color:'#1b629b',source},{id:'s2',name:'Выход',color:'#23734f',source}],default_scales:{in:'s1',out:'s2'}});
    }
    const flush=async()=>{for(let i=0;i<20;i++)await Promise.resolve()};
    const valid=(weight='125.340',overrides={})=>({ok:true,weight_kg:weight,stable:true,freshness:'current',overload:null,valid_for_ms:1900,message:'Стабильно',...overrides});
    return {api,element,settings,flush,valid,readings,records,requests,advance:ms=>{clock+=ms;intervals[0]()},
        loseResponse:()=>{failAfterCommit=true},offline:v=>{unavailable=v},postCount:()=>postCount};
}
async function runCases(arm,assert,seed){
    let f=fixture(arm,seed);f.readings.s1=f.valid();f.readings.s2=f.valid('18.620');
    f.settings('massagateway');await f.flush();
    assert.equal(f.api.getJournal().length,0,'no seeded journal');
    assert.equal(arm.includes('journalSyncStatus'),false,'footer references removed');
    assert.equal(f.element('journalContext-in').textContent.includes('SQLite:'),false,'no routine SQLite status');
    assert.equal(f.element('placesPlus').disabled,true,'no selected batch');
    assert.equal(f.element('journalBody-in').innerHTML.includes('colspan="6"'),true,'six input columns');
    assert.equal(f.element('weight-in').textContent,'125.3','one decimal on input');
    assert.equal(f.element('weight-out').textContent,'18.6','one decimal on output');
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
    assert.equal(f.api.getParts().join(','),'Целая,Целая','single part filled for each place');
    f.element('placesPlus').onclick();assert.equal(f.api.getParts().join(','),'Целая,Целая,Целая','single part automatically added');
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
    assert.equal(f.element('weighSave-in').disabled,true,'parts reset');
    assert.equal(f.api.getPlaces(),1,'reset places after successful save');
    f.api.selectOutput();assert.equal(f.element('weighSave-out').disabled,false);
    await f.element('weighSave-out').onclick();assert.equal(f.api.getJournal()[0].weight,18.62);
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
    f.loseResponse();await f.api.saveWeighing('in');
    assert.equal(f.records.length,before+1,'server committed before lost response');
    assert.equal(f.element('weighSave-in').textContent,'Повторить запись');
    await f.api.saveWeighing('in');assert.equal(f.records.length,before+1,'same UUID retry');
    assert.equal(f.requests.at(-1),f.requests.at(-2));
    f.api.selectDelete(record.id);await f.element('confirmDelete').onclick();
    assert.equal(f.api.getJournal().some(r=>r.id===record.id),false);
    f=fixture(arm,seed);f.settings('demo');await f.flush();f.api.selectInput(true);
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
