const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const assert=require('node:assert/strict');
const test=require('node:test');

test('settings keyboard opens only when the operator presses its button',()=>{
    const source=readFileSync(join(__dirname,'../static/js/settings.js'),'utf8');
    const begin=source.indexOf('const textInput=');
    const end=source.indexOf('async function openSettings()',begin);
    assert.ok(begin>=0&&end>begin,'keyboard listeners and button exist');
    const listeners={};
    const fallback={isConnected:true,readOnly:false,disabled:false,
        matches:()=>true,focus(){this.focused=true;}};
    const selected={isConnected:true,readOnly:false,disabled:false,
        matches:()=>true,focus(){this.focused=true;}};
    const body={
        addEventListener:(name,fn)=>{listeners[name]=fn;},
        querySelector:()=>fallback,
    };
    const keyboard={hidden:true,addEventListener:(name,fn)=>{listeners['keyboard:'+name]=fn;}};
    const toggle={};
    const opened=[];
    const hideKeyboard=()=>{keyboard.hidden=true;};
    const showKeyboard=input=>{opened.push(input);keyboard.hidden=false;};
    new Function('body','keyboard','el','showKeyboard','hideKeyboard','renderKeyboard',
        'target','layout','shift','busy','esc','Event',
        source.slice(begin,end))(
        body,keyboard,id=>id==='configKeyboardToggle'?toggle:null,
        showKeyboard,hideKeyboard,()=>{},null,'en',false,false,x=>x,class {});
    // A user can select and type into a field without triggering the touch keyboard.
    listeners.focusin({target:selected});
    assert.equal(keyboard.hidden,true);
    assert.equal(opened.length,0);
    assert.equal(listeners.click,undefined,'there is no automatic input-click popup');
    toggle.onclick();
    assert.deepEqual(opened,[selected],'explicit toggle targets the selected input');
    toggle.onclick();
    assert.equal(keyboard.hidden,true,'the same button closes it');
    selected.isConnected=false;
    toggle.onclick();
    assert.deepEqual(opened,[selected,fallback],'detached input falls back to first editable input');
});
