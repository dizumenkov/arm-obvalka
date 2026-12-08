const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const assert=require('node:assert/strict');
const test=require('node:test');

function fixture(arm){
    const nodes=new Map();let clock=1000,interval=null,respond=null;
    function element(id){
        if(!nodes.has(id))nodes.set(id,{id,disabled:false,hidden:false,dataset:{},textContent:'',innerHTML:'',
            classList:{toggle(){},add(){},remove(){}},setAttribute(){},addEventListener(){},
            querySelectorAll(){return []},showModal(){},close(){}});
        return nodes.get(id);
    }
    const doc={getElementById:element,hidden:false,addEventListener(){}};
    const win={};
    let readings={s1:{},s2:{}};
    const fetch=async url=>{
        const id=url.split('/').at(-2);
        const response=respond?await respond(id):readings[id];
        return {ok:true,json:async()=>({...response})};
    };
    class AbortController{constructor(){this.signal={}}abort(){}}
    const api=new Function('document','window','performance','setTimeout','clearTimeout','setInterval','AbortController','fetch',
        arm+'\nreturn {applyArmScaleSettings,startPoll,pauseScalePolling,renderMeta,renderOutput,saveWeighing,'+
        'getJournal:()=>journal,selectInput:(complete=true)=>{material="Полутуша говяжья";selectedParty="ГВ-241";places=2;partValues=complete?["Перед","Зад"]:["Перед",""];renderMeta()},'+
        'selectOutput:()=>{selectedProduct="g1";renderOutput()},setManual:(kind,value)=>{manualWeights[kind]=value;updateWeighButton(kind)}}'
    )(doc,win,{now:()=>clock},()=>1,()=>{},f=>{interval=f},AbortController,fetch);
    function settings(source){
        api.applyArmScaleSettings({scales:[{id:'s1',name:'Вход',color:'#1b629b',source},{id:'s2',name:'Выход',color:'#23734f',source}],default_scales:{in:'s1',out:'s2'}});
    }
    const flush=async()=>{for(let i=0;i<15;i++)await Promise.resolve()};
    const valid=(weight='125.340',overrides={})=>({ok:true,weight_kg:weight,stable:true,freshness:'current',overload:null,valid_for_ms:1900,message:'Стабильно',...overrides});
    return {api,element,settings,flush,valid,readings,advance:ms=>{clock+=ms;interval()},respond:f=>{respond=f}};
}
async function runCases(arm,assert){
    let f=fixture(arm);f.readings.s1=f.valid();f.readings.s2=f.valid('18.620');
    f.settings('massagateway');await f.flush();
    assert.equal(f.element('weighSave-in').disabled,true,'no selection');
    f.api.selectInput(false);assert.equal(f.element('weighSave-in').disabled,true,'incomplete parts');
    f.api.selectInput(true);assert.equal(f.element('weighSave-in').disabled,false,'stable + complete');
    const initial=f.api.getJournal().length;
    await f.element('weighSave-in').onclick();
    assert.equal(f.api.getJournal().length,initial+1);
    const record=f.api.getJournal().at(-1);
    assert.equal(record.weight,125.34);assert.equal(record.weightRaw,'125.34');assert.equal(record.scale,'s1');
    assert.equal(record.places,2);assert.equal(record.parts.join(','),'Перед,Зад');
    assert.equal(f.element('weighSave-in').disabled,true,'parts reset');
    f.api.selectOutput();assert.equal(f.element('weighSave-out').disabled,false);
    await f.element('weighSave-out').onclick();assert.equal(f.api.getJournal().at(-1).weight,18.62);
    f.api.selectInput(true);
    for(const reading of [f.valid('0'),f.valid('-1'),f.valid('125',{stable:false}),f.valid('125',{stable:null}),f.valid('125',{overload:true}),f.valid('125',{valid_for_ms:0}),{ok:false,message:'Нет связи'}]){
        f.readings.s1=reading;f.api.startPoll('in');await f.flush();
        assert.equal(f.element('weighSave-in').disabled,true);
    }
    f.readings.s1=f.valid();f.api.startPoll('in');await f.flush();
    assert.equal(f.element('weighSave-in').disabled,false,'re-enabled on new stable poll');
    f.advance(2000);assert.equal(f.element('weighSave-in').disabled,true,'expired');
    f.api.startPoll('in');await f.flush();
    const before=f.api.getJournal().length;
    f.readings.s1=f.valid('126.340');
    await f.api.saveWeighing('in');assert.equal(f.api.getJournal().length,before,'changed weight must not save');
    f.api.startPoll('in');await f.flush();
    let resolve;f.respond(()=>new Promise(r=>{resolve=r}));
    const saving=f.api.saveWeighing('in');
    assert.equal(f.element('weighSave-in').disabled,true,'in-flight guard');
    await f.api.saveWeighing('in');f.api.selectInput(false);resolve(f.valid('126.340'));await saving;
    assert.equal(f.api.getJournal().length,before,'changed parts while confirming');
    f=fixture(arm);f.settings('demo');f.api.selectInput(true);
    assert.equal(f.element('weighSave-in').disabled,true,'manual empty');
    f.api.setManual('in',12.5);assert.equal(f.element('weighSave-in').disabled,false);
    await f.api.saveWeighing('in');assert.equal(f.api.getJournal().at(-1).weight,12.5);
    assert.equal(f.element('weighSave-in').disabled,true,'manual reset');
}

test('weighing button and capture: stable, parts, manual, errors, races',()=>runCases(readFileSync(join(__dirname,'../static/js/arm.js'),'utf8'),assert));
