const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const assert = require('node:assert/strict');
const test = require('node:test');

const code = readFileSync(join(__dirname, '../static/js/refresh_materials.js'), 'utf8');

function fixture() {
    let handler, reply = {ok:true,status:200,json:async()=>({ok:true,message:'Остатки сырья обновлены из 1С.'})};
    const requests = [], calls = [];
    const button = {
        disabled:false,attrs:{},
        addEventListener(name,fn) { assert.equal(name,'click');handler=fn; },
        setAttribute(name,value) { this.attrs[name]=value; }
    };
    const message = {textContent:''};
    const document = {getElementById(id) {
        if(id==='refreshMaterials')return button;
        if(id==='message-in')return message;
        throw new Error('Unexpected element: '+id);
    }};
    const window = {refreshArmJournal:async()=>{
        calls.push('refresh');
        return true;
    }};
    const fetch = async (path,options)=>{
        requests.push({path,options});
        return await reply;
    };
    new Function('document','window','fetch',code)(document,window,fetch);
    return {
        button,message,requests,calls,window,
        click:()=>handler(),response:r=>reply=r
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
