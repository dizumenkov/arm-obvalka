const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const test = require('node:test');
const assert = require('node:assert/strict');
const code = readFileSync(join(__dirname, '../static/js/workstation_identity.js'), 'utf8');
const ID = 'ab940f8b-6436-4e92-ac9b-e0e263394f9b';

function fixture() {
    const nodes = new Map(), requests = [], writes = [];
    let reply = {ok:true, json:async()=>({workstation_id:ID})}, copies = 0;
    function node(id) {
        if (!nodes.has(id)) nodes.set(id, {
            open:true, value:'', disabled:true, textContent:'', listeners:{}, selected:false,
            addEventListener(event,fn) { this.listeners[event] = fn; },
            focus() {}, select() { this.selected=true; }, setSelectionRange() {}
        });
        return nodes.get(id);
    }
    const navigator = {clipboard:{writeText:async v=>writes.push(v)}};
    let fallback = true;
    const document = {getElementById:node, execCommand:()=>{copies++;return fallback;}};
    class AbortController { constructor(){this.signal={};} abort(){this.signal.aborted=true;} }
    const fetch = async (url,options)=>{requests.push({url,options});return await reply;};
    new Function('document','navigator','fetch','AbortController','setTimeout','clearTimeout',code)(
        document,navigator,fetch,AbortController,()=>1,()=>{});
    return {node, requests, writes, navigator, copies:()=>copies, fallback:v=>fallback=v,
        response:r=>reply=r,
        open:async()=>{node('armSettingsDialog').open=true;await node('openArmSettings').listeners.click();},
        close:()=>{node('armSettingsDialog').open=false;node('armSettingsDialog').listeners.close();},
        copy:()=>node('copyWorkstationId').listeners.click()};
}

test('load stable ID and copy via modern clipboard', async()=>{
    const f=fixture();await f.open();
    assert.equal(f.node('workstationId').value,ID);
    assert.equal(f.node('copyWorkstationId').disabled,false);
    assert.equal(f.requests[0].url,'/api/workstation/identity');
    assert.equal(f.requests[0].options.cache,'no-store');
    await f.copy();assert.deepEqual(f.writes,[ID]);assert.equal(f.copies(),0);
    f.close();assert.equal(f.node('workstationId').value,'');
    await f.open();assert.equal(f.node('workstationId').value,ID);
});

test('HTTP clipboard fallback and denied-copy selection',async()=>{
    const f=fixture();delete f.navigator.clipboard;await f.open();await f.copy();
    assert.equal(f.copies(),1);assert.equal(f.node('workstationId').selected,true);
    f.fallback(false);await f.copy();
    assert.notEqual(f.node('workstationIdStatus').textContent,'');
});

test('clipboard rejection falls back',async()=>{
    const f=fixture();f.navigator.clipboard.writeText=async()=>{throw Error('denied');};
    await f.open();await f.copy();assert.equal(f.copies(),1);
});

test('invalid, empty or failed response does not invent an ID',async()=>{
    const f=fixture();
    for (const response of [
        {ok:false,json:async()=>({error:'unavailable'})},
        {ok:true,json:async()=>({workstation_id:'invalid'})},
        {ok:true,json:async()=>({workstation_id:'00000000-0000-0000-0000-000000000000'})}
    ]) {
        f.response(response);await f.open();
        assert.equal(f.node('workstationId').value,'');
        assert.equal(f.node('copyWorkstationId').disabled,true);
    }
});

test('closing dialog cancels display of old response',async()=>{
    const f=fixture();let resolve;
    f.response(new Promise(r=>resolve=r));const loading=f.open();f.close();
    resolve({ok:true,json:async()=>({workstation_id:ID})});await loading;
    assert.equal(f.node('workstationId').value,'');
    assert.equal(f.node('copyWorkstationId').disabled,true);
});
