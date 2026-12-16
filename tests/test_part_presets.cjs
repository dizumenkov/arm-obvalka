const test=require('node:test');
const assert=require('node:assert/strict');
const {createPartPresetStore,STORAGE_KEY}=require('../static/js/part_presets.js');

function storage(){
    const data=new Map();
    return {
        getItem(key){return data.get(key)||null},
        setItem(key,value){data.set(key,value)},
        data,
    };
}
const options=['leg','shoulder','breast'];

test('remembers the exact part composition for each material UID and place count',()=>{
    const s=storage(),prefs=createPartPresetStore(s);
    assert.equal(prefs.get('uid-a',2,options),null);
    assert.equal(prefs.set('uid-a',2,['leg','breast'],options),true);
    assert.equal(prefs.set('uid-a',3,['breast','shoulder','leg'],options),true);
    assert.equal(prefs.set('uid-b',2,['breast','breast'],options),true);
    assert.deepEqual(prefs.get('uid-a',2,options),['leg','breast']);
    assert.deepEqual(prefs.get('uid-a',3,options),['breast','shoulder','leg']);
    assert.deepEqual(prefs.get('uid-b',2,options),['breast','breast']);
    assert.equal(prefs.get('uid-a',4,options),null);
    const reopened=createPartPresetStore(s);
    assert.deepEqual(reopened.get('uid-a',2,options),['leg','breast']);
    assert.deepEqual(reopened.get('uid-a',3,options),['breast','shoulder','leg']);
    assert.equal(JSON.parse(s.getItem(STORAGE_KEY)).version,1);
});

test('does not reuse obsolete part options or apply an incomplete composition',()=>{
    const prefs=createPartPresetStore(storage());
    assert.equal(prefs.set('uid-a',2,['leg',''],options),false);
    assert.equal(prefs.set('uid-a',2,['leg','unknown'],options),false);
    assert.equal(prefs.set('uid-a',2,['leg','breast'],options),true);
    assert.equal(prefs.get('uid-a',2,['leg','shoulder']),null);
    assert.deepEqual(prefs.get('uid-a',2,options),['leg','breast']);
    assert.equal(prefs.get('uid-a',1,options),null);
});

test('bad storage and unavailable browser storage do not prevent entering parts',()=>{
    const broken={getItem(){throw new Error('denied')},setItem(){throw new Error('denied')}};
    const prefs=createPartPresetStore(broken);
    assert.equal(prefs.set('uid',2,['leg','leg'],options),true);
    assert.deepEqual(prefs.get('uid',2,options),['leg','leg']);
    const s=storage();
    s.setItem(STORAGE_KEY,'{malformed');
    assert.equal(createPartPresetStore(s).get('uid',2,options),null);
    assert.equal(prefs.set('',2,['leg','leg'],options),false);
    assert.equal(prefs.set('uid',100,Array(100).fill('leg'),options),false);
});

test('stored arrays are copied, not mutable references',()=>{
    const prefs=createPartPresetStore(storage());
    const composition=['leg','shoulder'];
    assert.equal(prefs.set('uid',2,composition,options),true);
    composition[0]='breast';
    const loaded=prefs.get('uid',2,options);
    assert.deepEqual(loaded,['leg','shoulder']);
    loaded[0]='breast';
    assert.deepEqual(prefs.get('uid',2,options),['leg','shoulder']);
});
