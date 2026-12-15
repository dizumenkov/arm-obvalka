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

test('batch ordering hint removed without losing material/party tables or controls',()=>{
    assert.doesNotMatch(html,/Остаток суммарно по партии · сначала старые/);
    const start=html.indexOf('<div class="picker">');
    assert.ok(start>=0);
    const end=html.indexOf('<div class="weigh" id="weigh-in">',start);
    const input=html.slice(start,end);
    assert.doesNotMatch(input,/class="source-footer"/,'no redundant footer taking table height');
    for(const id of ['materialScroll','partyScroll','materialBody','partyBody',
                      'inputMeta','placesMinus','placesPlus','partsBtn'])
        assert.ok(input.includes('id="'+id+'"'),id+' remains accessible');
    for(const id of ['materialSortName','materialSortBalance','partySortDate','partySortBalance'])
        assert.ok(input.includes('id="'+id+'"'),'sort control '+id+' remains accessible');
});

test('material and party headers are shorter while keeping the same row typography',()=>{
    const head=[...css.matchAll(/\.material-table thead th,\s*\.party-table thead th\s*\{([^}]+)\}/g)].at(-1)?.[1];
    assert.ok(head,'both headers share the compact padding rule');
    assert.match(head,/padding-top:\s*2px;/);
    assert.match(head,/padding-bottom:\s*2px;/);
    const sort=css.match(/\.material-table \.input-sort-btn,\s*\.party-table \.input-sort-btn\s*\{([^}]+)\}/)?.[1];
    assert.ok(sort,'both sort buttons use the same reduced height');
    assert.match(sort,/min-height:\s*34px;/);
    assert.match(sort,/padding-top:\s*0;/);
    assert.match(sort,/padding-bottom:\s*0;/);
    assert.match(rule('.party-table td'),/height:\s*44px;/);
    assert.match(css,/\.material-table td\s*\{[^}]*font-size:\s*14px;/,
        'both tables retain the same desktop type size');
    assert.match(css,/\.party-table td\s*\{[^}]*font-size:\s*14px;/);
});

test('table viewport gives priority to three material rows and four batch rows',()=>{
    assert.match(css,/@media\s*\(min-width:\s*1200px\)\s*and\s*\(min-height:\s*800px\)\s*\{\s*\.picker \.list-panel:has\(\.material-scroll\)\s*\{[^}]*flex:\s*3 1 0;/);
    assert.match(css,/\.picker \.list-panel:has\(\.party-scroll\)\s*\{[^}]*flex:\s*4 1 0;/);
    assert.match(css,/@media\s*\(max-width:\s*1199px\),\s*\(max-height:\s*799px\)\s*\{/);
    assert.match(css,/\.material-scroll\s*\{\s*height:\s*171px;/,
        '39px heading + 3 x 44px material rows');
    assert.match(css,/\.party-scroll\s*\{\s*height:\s*215px;/,
        '39px heading + 4 x 44px party rows');
    assert.match(css,/\.raw-list-layout > \.table-scroll\s*\{[^}]*overscroll-behavior-y:\s*contain;/,
        'smaller viewports still scroll independently');
});
