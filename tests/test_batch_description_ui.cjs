const assert = require('node:assert/strict');
const test = require('node:test');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');

const source = readFileSync(join(__dirname, '../static/js/arm.js'), 'utf8');
const css = readFileSync(join(__dirname, '../static/css/workstation.css'), 'utf8');

function sourceBetween(start, end) {
    const a=source.indexOf(start),b=source.indexOf(end,a+start.length);
    assert.ok(a>=0 && b>a, 'functions must exist in arm.js');
    return source.slice(a,b);
}

const order=sourceBetween('function orderInputRows(rows,table){','function renderInputSortHeaders(){');
const unconfirmed=sourceBetween('function unconfirmedInputWeights(){','function materialRows(targetStage=stage){');
const rows=sourceBetween('function partyRows(){','function bindRows(');
const render=sourceBetween('function selectMaterialRow(id){','function renderOutput(){');

function fixture(stock, material='Полутуша говяжья') {
    const containers={
        materialBody:{innerHTML:''},
        partyBody:{innerHTML:''},
    };
    const esc=v=>String(v).replace(/[&<>"']/g,c=>({
        '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'
    }[c]));
    const boot = new Function(
        '$','materialRows','resetPlaces','resetReading','renderMeta',
        'setMessage','fmt','fmtStock','esc','bindRows','availableStock','material',
        'const minimumStockKg=20; const inputSort={party:{key:"date",direction:"asc"}};\n'+
        'const journal=[],stage="g";\n'+unconfirmed+'\n'+
        'function renderInputSortHeaders(){}\n'+order+'\nlet selectedMaterialUID=null;let selectedParty=null;\n'+rows+'\n'+render+
        '\nreturn {renderInput, partyRows};'
    );
    const handlers=boot(
        id=>containers[id],
        ()=>[{name:material,balance:50}],
        ()=>{},()=>{},()=>{},()=>{},
        x=>String(x),x=>String(x),esc,()=>{},
        ()=>stock.filter(x=>x.balance>0),
        material
    );
    handlers.renderInput();
    return {html:containers.partyBody.innerHTML, rows:handlers.partyRows()};
}

test('batch description appears below title/date in smaller multiline type',()=>{
    const sample='Смена 2\nКатегория: <Высшая> & контроль';
    const f=fixture([{name:'Полутуша говяжья',party:'П-001',
        partyDate:'2026-12-10',partyDescription:sample,balance:25}]);
    assert.match(f.html,/class="party-main"/);
    assert.match(f.html,/class="party-description"/);
    assert.ok(f.html.indexOf('party-description') > f.html.indexOf('party-date'));
    assert.match(f.html,/Смена 2\nКатегория:/);
    assert.match(f.html,/&lt;Высшая&gt; &amp; контроль/);
    assert.doesNotMatch(f.html,/<Высшая>/);
    assert.match(css,/\.party-table \.party-description\s*\{/);
    assert.match(css,/font-size:\s*11px/);
    assert.match(css,/white-space:\s*pre-wrap/);
    assert.match(source,/\$\{esc\(r\.description\)\}/);
});

test('old batches without descriptions retain normal row and are clickable',()=>{
    const f=fixture([{name:'Полутуша говяжья',party:'П-002',
        partyDate:'2026-12-10',balance:20}]);
    assert.match(f.html,/data-key="П-002"/);
    assert.match(f.html,/party-code/);
    assert.doesNotMatch(f.html,/class="party-description"/);
});

test('stock from multiple cells sums by party and retains its description',()=>{
    const f=fixture([
        {name:'Полутуша говяжья',party:'П-003',partyDate:'2026-12-10',
         balance:20},
        {name:'Полутуша говяжья',party:'П-003',partyDate:'2026-12-10',
         partyDescription:'Строка 1\nСтрока 2',balance:30}
    ]);
    assert.equal(f.rows.length,1);
    assert.equal(f.rows[0].balance,50);
    assert.equal(f.rows[0].description,'Строка 1\nСтрока 2');
    assert.match(f.html,/class="party-description"/);
});
