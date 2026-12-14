const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const assert=require('node:assert/strict');
const test=require('node:test');

test('label builder exposes dynamic sources, formatting, styles, rotation, and extra labels',()=>{
    const source=readFileSync(join(__dirname,'../static/js/settings.js'),'utf8');
    const begin=source.indexOf('function renderMarking(){');
    const end=source.indexOf('function renderSystem(){',begin);
    assert.ok(begin>=0&&end>begin);
    const field=(title,path,o={})=>`<span>${title}: ${path} ${JSON.stringify(o.choices||[])}</span>`;
    const section=x=>x;
    const esc=x=>String(x).replaceAll('<','&lt;').replaceAll('&','&amp;');
    const standard=(add={})=>({enabled:true,x_mm:2,y_mm:2,w_mm:36,font_pt:9,
        max_lines:2,align:'left',bold:false,...add});
    const body={innerHTML:''};
    const draft={
        label_printing:{
            printer:'',auto_print:false,width_mm:57,height_mm:80,gap_mm:2,dpi:203,
            copies:1,page_rotation:90,mode:'driver',
            layout:{
                title:standard({source:'stage_name'}),
                product:standard({source:'full_name'}),
                weight:standard({unit:'g',decimals:0}),
                batch:standard(),
                date:standard({format:'%d.%m.%Y'}),
                barcode:{enabled:true,x_mm:40,y_mm:7,w_mm:17,
                    height_mm:14,rotation:90,align:'right'},
                fixed_texts:[
                    {...standard({font_pt:8}),text:'Строго при +4°C'},
                    {...standard({font_pt:12,bold:true}),text:'Партия №1'},
                ],
            }
        },
        product_marking:{
            batch_template:'(01){GTIN}(11){YYMMDD}',
            barcode_template:'(01){GTIN}(11){YYMMDD}(3103){WEIGHT6}',
        },
    };
    new Function('body','draft','field','esc','section',
        source.slice(begin,end)+'renderMarking();'
    )(body,draft,field,esc,section);
    for(const part of [
        'label_printing.layout.title.source',
        'label_printing.layout.product.source',
        'label_printing.layout.weight.unit',
        'label_printing.layout.weight.decimals',
        'label_printing.layout.date.format',
        'label_printing.layout.batch.align',
        'label_printing.layout.batch.bold',
        'label_printing.layout.barcode.align',
        'label_printing.page_rotation',
        'label_printing.layout.fixed_texts.0.text',
        'label_printing.layout.fixed_texts.1.text',
        'label_printing.layout.fixed_texts.1.bold',
        'data-fixed-add="1"',
        'data-fixed-remove="0"',
        'data-fixed-remove="1"',
        'Слева','Справа',
    ])assert.ok(body.innerHTML.includes(part),'missing '+part);
    assert.ok(body.innerHTML.includes('Номер партии'));
    assert.ok(body.innerHTML.includes('без подписей'));
});

test('add and remove fixed labels are handled independently of field editing',()=>{
    const source=readFileSync(join(__dirname,'../static/js/settings.js'),'utf8');
    assert.match(source,/const add=e\.target\.closest\('\[data-fixed-add\]'\)/);
    assert.match(source,/fixed\.push\(\{enabled:true,text:'Новая надпись'/);
    assert.match(source,/fixed\.splice\(index,1\);renderMarking\(\)/);
    assert.match(source,/const path=c\.dataset\.field,value=typedValue\(c\)/);
});
