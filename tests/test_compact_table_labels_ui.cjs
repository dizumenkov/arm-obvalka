const assert=require('node:assert/strict');
const test=require('node:test');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');

const source=(p)=>readFileSync(join(__dirname,'..',p),'utf8');
const html=source('templates/index.html');
const css=source('static/css/workstation.css');
const js=source('static/js/arm.js');

function rule(selector){
    const i=css.lastIndexOf(selector+' {');
    assert.ok(i>=0,'missing CSS override for '+selector);
    const end=css.indexOf('}',i);
    assert.ok(end>i);
    return css.slice(i,end);
}

test('party table matches material table font, numeric size and compact row height',()=>{
    const cells=rule('.party-table td');
    assert.match(cells,/height:\s*44px;/,'batch row same as nomenclature');
    assert.match(cells,/font-size:\s*14px;/,'batch uses nomenclature font size');
    assert.match(cells,/padding:\s*7px 9px;/);
    const labels=css.match(/\.party-table \.party-main \.party-code,\s*\.party-table \.party-main \.party-date\s*\{([^}]+)\}/)?.[1];
    assert.ok(labels,'batch code and date must have same typography');
    assert.match(labels,/font-size:\s*14px;/);
    assert.match(labels,/font-weight:\s*600;/);
    assert.match(rule('.party-table td.num'),/font-size:\s*14px;/);
    assert.match(css,/\.party-table \.party-description\s*\{/,'long descriptions remain available');
    assert.match(js,/class="party-description"/,'1C party descriptions are still rendered');
});

test('remove redundant captions, counters and footer hints without removing controls',()=>{
    for(const caption of [
        'Готовая продукция этапа',
        'Порядок по приоритету вывода',
        'Вес за сегодня на кнопках',
        'Этап производства · активные на сегодня',
    ])assert.ok(!html.includes(caption),'remove caption: '+caption);
    assert.doesNotMatch(js,/Позиций:|кнопок:|Активных:/);
    assert.doesNotMatch(html,/id="productCount"/);
    assert.doesNotMatch(js,/productCount/);
    for(const id of ['stageButtons','productGrid','materialBody','partyBody',
                      'journalBody-in','journalBody-out','sumScope-in','sumScope-out',
                      'refreshMaterials'])assert.ok(html.includes('id="'+id+'"'),id+' remains');
});

test('only true 1C or SQLite warnings are shown below stage and journal titles',()=>{
    assert.match(html,/class="toolbar-top" id="stageStatusBar" hidden/);
    assert.match(css,/\.toolbar-top\[hidden\]\s*\{[^}]*display:\s*none/);
    assert.match(js,/stageWarning=stageSyncState\?\.state==='fallback'/);
    assert.match(js,/\$\('stageStatusBar'\)\.hidden=!stageWarning/);
    for(const kind of ['in','out']){
        assert.match(html,new RegExp('id="journalContext-'+kind+'" hidden'));
    }
    assert.doesNotMatch(js,/journalContext\.textContent=stageName\(stage\)/);
    assert.match(js,/journalContext\.textContent=journalReady\?'':'SQLite: журнал недоступен или загружается'/);
    assert.match(js,/journalContext\.hidden=journalReady/);
});

test('stage total text and weight are in one nonwrapping line for both journals',()=>{
    for(const kind of ['in','out']){
        assert.ok(html.includes('<span>Итого по этапу, кг</span><strong id="sumScope-'+kind+'"></strong>'));
    }
    const total=rule('.journal-head .total');
    assert.match(total,/flex-direction:\s*row;/,'totals label and number inline');
    assert.match(total,/align-items:\s*baseline;/);
    assert.match(total,/white-space:\s*nowrap;/);
    assert.match(total,/gap:\s*6px;/);
    assert.match(rule('.journal-head .total span'),/font-size:\s*12px;/);
    assert.match(js,/\$\('sumScope-'\+kind\)\.textContent=fmt\(sum\(scope\)\)/,
                 'weight totals are still calculated');
});
