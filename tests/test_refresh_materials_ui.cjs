const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const assert = require('node:assert/strict');
const test = require('node:test');

const code = readFileSync(join(__dirname, '../static/js/refresh_materials.js'), 'utf8');

function fixture() {
    let handler, reply = {ok:true,status:200,json:async()=>({ok:true,message:'Остатки сырья обновлены из 1С.'})};
    const requests = [], calls = [], timers = new Map(); let timerId = 0;
    const button = {
        disabled:false,attrs:{},
        addEventListener(name,fn) { assert.equal(name,'click');handler=fn; },
        setAttribute(name,value) { this.attrs[name]=value; }
    };
    const message = {textContent:''};
    const dialog = {open:false};
    const document = {hidden:false,getElementById(id) {
        if(id==='armSettingsDialog')return dialog;
        if(id==='refreshMaterials')return button;
        if(id==='message-in')return message;
        throw new Error('Unexpected element: '+id);
    }};
    const window = {refreshArmJournal:async()=>{
        calls.push('refresh');
        return true;
    }};
    const fetch = async (path,options)=>{
        if(path==='/api/settings')return {ok:true,json:async()=>({one_c:{materials_refresh_interval_seconds:0}})};
        requests.push({path,options});
        return await reply;
    };
    const setTimeout = (fn,ms)=>{const id=++timerId;timers.set(id,{fn,ms});return id;};
    const clearTimeout = id=>timers.delete(id);
    new Function('document','window','fetch','setTimeout','clearTimeout',code)(
        document,window,fetch,setTimeout,clearTimeout);
    return {
        button,message,requests,calls,window,
        click:()=>handler(),response:r=>reply=r,dialog,document,timers,
        tick:async()=>{const [id,t]=[...timers][0];if(!t)return;timers.delete(id);await t.fn();}
    };
}

test('refresh icon is in Input Raw title, not in Settings dialog',()=>{
    const html = readFileSync(join(__dirname,'../templates/index.html'),'utf8');
    const settings = readFileSync(join(__dirname,'../static/js/settings.js'),'utf8');
    const start = html.indexOf('<section class="side panel" aria-label="Вход сырья">');
    const end = html.indexOf('<div class="picker">',start);
    const title = html.slice(start,end);
    assert.ok(start>=0 && end>start);
    assert.match(title,/<h2>Вход сырья<\/h2>/);
    assert.match(title,/<button[^>]*id="refreshMaterials"[^>]*title="Обновить сырьё из 1С"/);
    assert.match(title,/<svg\b/);
    assert.match(html,/js\/refresh_materials\.js/);
    assert.equal(settings.includes('refreshMaterials'),false);
    const css = readFileSync(join(__dirname,'../static/css/workstation.css'),'utf8');
    assert.match(css,/\.materials-refresh-btn\s*\{/);
    assert.match(css,/min-height:\s*46px/);
});

test('successful refresh POST uses settings guard, reloads catalog and reports success',async()=>{
    const f=fixture();
    await f.click();
    assert.equal(f.requests.length,1);
    const req=f.requests[0];
    assert.equal(req.path,'/api/settings/refresh-materials');
    assert.equal(req.options.method,'POST');
    assert.equal(req.options.body,'{}');
    assert.equal(req.options.cache,'no-store');
    assert.equal(req.options.credentials,'same-origin');
    assert.equal(req.options.headers['X-ARM-Settings'],'1');
    assert.deepEqual(f.calls,['refresh']);
    assert.equal(f.message.textContent,'Остатки сырья обновлены из 1С.');
    assert.equal(f.button.disabled,false);
    assert.equal(f.button.attrs['aria-busy'],'false');
});

test('multiple taps in flight do not send duplicate GetMaterials requests',async()=>{
    const f=fixture();let finish;
    f.response(new Promise(resolve=>{finish=resolve;}));
    const first=f.click();
    const second=f.click();
    assert.equal(f.button.disabled,true);
    assert.equal(f.button.attrs['aria-busy'],'true');
    assert.equal(f.message.textContent,'Запрашиваем партии и остатки сырья из 1С…');
    assert.equal(f.requests.length,1);
    finish({ok:true,status:200,json:async()=>({ok:true})});
    await Promise.all([first,second]);
    assert.equal(f.requests.length,1);
    assert.equal(f.calls.length,1);
    assert.equal(f.button.disabled,false);
});

test('server refusing a refresh preserves displayed stock and shows error',async()=>{
    const f=fixture();
    f.response({ok:true,status:200,json:async()=>({ok:false,message:'Нет снимка GetStages.'})});
    await f.click();
    assert.equal(f.message.textContent,'Нет снимка GetStages.');
    assert.deepEqual(f.calls,[]);
    assert.equal(f.button.disabled,false);
});

test('HTTP error and network failure show errors, never refresh catalog',async()=>{
    const f=fixture();
    f.response({ok:false,status:409,json:async()=>({error:'Другая операция выполняется.'})});
    await f.click();
    assert.equal(f.message.textContent,'Другая операция выполняется.');
    assert.deepEqual(f.calls,[]);
    f.response(Promise.reject(new Error('Нет связи с сервером')));
    await f.click();
    assert.equal(f.message.textContent,'Нет связи с сервером');
    assert.deepEqual(f.calls,[]);
    assert.equal(f.button.disabled,false);
});

test('catalog refresh failure advises screen reload without misreporting 1C failure',async()=>{
    const f=fixture();
    f.window.refreshArmJournal=async()=>false;
    await f.click();
    assert.match(f.message.textContent,/Остатки сырья получены из 1С/);
    assert.match(f.message.textContent,/экран не обновился/);
    assert.equal(f.button.disabled,false);
});

test('automatic GetMaterials interval is configurable and disabled by default',async()=>{
    const f=fixture();
    assert.equal(f.timers.size,0);
    f.window.configureMaterialsRefresh(30);
    assert.equal(f.timers.size,1);
    assert.equal([...f.timers.values()][0].ms,30000);
    await f.tick();
    assert.equal(f.requests.length,1);
    assert.deepEqual(f.calls,['refresh']);
    assert.equal(f.timers.size,1,'re-arm after completion');
    f.window.configureMaterialsRefresh(0);
    assert.equal(f.timers.size,0);
});

test('automatic refresh skips hidden window and settings dialog',async()=>{
    const f=fixture();
    f.window.configureMaterialsRefresh(60);
    f.document.hidden=true;
    await f.tick();
    assert.equal(f.requests.length,0);
    f.document.hidden=false;f.dialog.open=true;
    await f.tick();
    assert.equal(f.requests.length,0);
    f.dialog.open=false;
    await f.tick();
    assert.equal(f.requests.length,1);
    f.window.configureMaterialsRefresh(0);
});

test('changing refresh interval cancels previous timer and rejects bad values',async()=>{
    const f=fixture();
    f.window.configureMaterialsRefresh(30);
    const oldId=[...f.timers.keys()][0];
    f.window.configureMaterialsRefresh(120);
    assert.equal(f.timers.has(oldId),false);
    assert.equal([...f.timers.values()][0].ms,120000);
    f.window.configureMaterialsRefresh(5);
    assert.equal([...f.timers.values()][0].ms,120000,'invalid value does not change schedule');
    f.window.configureMaterialsRefresh(0);
    assert.equal(f.timers.size,0);
});
