const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const assert=require('node:assert/strict');
const test=require('node:test');
const source=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
const uuid='00000000-0000-4000-8000-000000000001';

test('pending UUID is persisted and reconciled after reload, without POST',async()=>{
    const storage=new Map(),calls=[],messages=[];
    const window={localStorage:{getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)}};
    const document={body:{classList:{contains:()=>false}}};
    const section=source.slice(source.indexOf('const pendingCapture='),source.indexOf('const esc='));
    const build=()=>new Function('window','document','journalRequest','setMessage','fmt','refreshJournal','renderStage','updateWeighButton','saveBusy',
        section+'\nreturn {persistPendingCapture,restorePendingCaptures,pendingCapture};')(
        window,document,async (path,method)=>{
            calls.push([path,method]);
            return {id:uuid,committed:true,record:{name:'Meat',weight_kg:'10'}};
        },(kind,msg)=>messages.push(msg),String,async()=>true,()=>{},()=>{},{in:false,out:false});
    const first=build();
    first.persistPendingCapture('in',{payload:{id:uuid,kind:'in'}});
    assert.equal(storage.size,1);
    const reopened=build();
    await reopened.restorePendingCaptures();
    assert.equal(calls.length,1);
    assert.equal(calls[0][0],'/api/weighings/'+uuid+'/capture-status');
    assert.equal(calls[0][1],undefined);
    assert.equal(reopened.pendingCapture.in,null);
    assert.equal(storage.size,0);
    assert.match(messages.at(-1),/SQLite/);
});

test('periodic journal refresh never overlaps; explicit refresh follows active request',async()=>{
    const section=source.slice(source.indexOf('let journalFlight='),source.indexOf('async function refreshJournalOnce()'));
    const pending=[];
    const run=new Function('refreshJournalOnce',section+'\nreturn refreshJournal;')(()=>new Promise(resolve=>pending.push(resolve)));
    const first=run(false);
    assert.equal(run(false),first);
    const second=run(true);
    assert.equal(run(true),second);
    assert.equal(pending.length,1);
    pending.shift()(true);
    await first;
    await Promise.resolve();
    assert.equal(pending.length,1);
    pending.shift()(true);
    assert.equal(await second,true);
});
