const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const assert=require('node:assert/strict');
const test=require('node:test');

test('marking settings tab exposes both verified GS1 rules and sample',()=>{
    const page=readFileSync(join(__dirname,'../templates/index.html'),'utf8');
    const js=readFileSync(join(__dirname,'../static/js/settings.js'),'utf8');
    assert.match(page,/data-tab="marking"[^>]*>Печать этикеток<\/button>/);
    assert.match(js,/else if\(tab==='marking'\)renderMarking\(\)/);
    const begin=js.indexOf('function renderMarking(){');
    const end=js.indexOf('function renderCache(){',begin);
    assert.ok(begin>=0&&end>begin);
    const body={innerHTML:''};
    const draft={label_printing:{printer:'',auto_print:false,width_mm:80,height_mm:50,gap_mm:2,dpi:203},product_marking:{
        batch_template:'(01){GTIN}(11){YYMMDD}',
        barcode_template:'(01){GTIN}(11){YYMMDD}(3103){WEIGHT6}'
    }};
    const field=(label,path)=>'<label>'+label+' '+path+'</label>';
    const section=x=>'<h3>'+x+'</h3>';
    const esc=x=>String(x).replaceAll('&','&amp;').replaceAll('<','&lt;');
    new Function('body','draft','field','esc','section',js.slice(begin,end)+'renderMarking();')(
        body,draft,field,esc,section);
    assert.match(body.innerHTML,/Номер партии готовой продукции/);
    assert.match(body.innerHTML,/ШК взвешенной продукции/);
    assert.match(body.innerHTML,/\(01\)04601234567894\(11\)261214/);
    assert.match(body.innerHTML,/\(01\)04601234567894\(11\)261214\(3103\)012345/);
    assert.match(body.innerHTML,/product_marking\.batch_template/);
    assert.match(body.innerHTML,/label_printing\.printer/);
    assert.match(body.innerHTML,/label_printing\.auto_print/);
    assert.match(body.innerHTML,/product_marking\.barcode_template/);
});

test('outgoing journal shows FullName, incoming journal hides it and prints only outgoing',()=>{
    const js=readFileSync(join(__dirname,'../static/js/arm.js'),'utf8');
    const start=js.indexOf('function renderJournal(kind){');
    const end=js.indexOf('function setStage(id){',start);
    assert.ok(start>=0&&end>start,'journal renderer exists');
    const method=js.slice(start,end);
    const html=readFileSync(join(__dirname,'../templates/index.html'),'utf8');
    const incomingHeader=html.match(/<thead><tr>(.*?)<\/tr><\/thead><tbody id="journalBody-in"/s)?.[1];
    assert.ok(incomingHeader,'incoming journal header exists');
    assert.doesNotMatch(incomingHeader,/FullName|Печать/);
    assert.match(incomingHeader,/Номенклатура/);
    assert.match(incomingHeader,/Удалить/);
    assert.match(method,/journal-full-name/);
    assert.doesNotMatch(method,/journal-full-name-cell/);
    assert.match(method,/kind==='out'\?\x60<span class="record-meta journal-full-name">/,'FullName only in outgoing branch');
    assert.match(method,/kind==='out'\? \x60<button class="print-record"/,'print action only in outgoing branch');
    assert.doesNotMatch(method,/Партия:|ШК:|gs1-marking|gs1-barcode/,'no label marking in journal');
    assert.match(method,/class="journal-actions-group"/);
    assert.match(method,/class="print-record"[^]*?class="del"/,'print action directly before delete');
});
