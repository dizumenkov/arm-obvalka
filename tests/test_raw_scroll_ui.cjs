const assert = require('node:assert/strict');
const test = require('node:test');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');

const html = readFileSync(join(__dirname,'../templates/index.html'),'utf8');
const js = readFileSync(join(__dirname,'../static/js/raw_scroll.js'),'utf8');
const css = readFileSync(join(__dirname,'../static/css/workstation.css'),'utf8');

test('raw and batch tables each have large up and down touch buttons',()=>{
    for(const [id,tbody] of [['materialScroll','materialBody'],['partyScroll','partyBody']]){
        assert.match(html,new RegExp('id="'+id+'"[^>]*>[\\s\\S]*?id="'+tbody+'"'));
        for(const direction of ['-1','1']){
            assert.match(html,new RegExp('data-scroll-target="'+id+'" data-scroll-direction="'+direction+'"'));
        }
    }
    assert.match(html,/js\/raw_scroll\.js/);
    assert.match(css,/\.raw-scroll-arrow\s*\{[^}]*min-height:\s*46px/);
    assert.match(css,/::-webkit-scrollbar\s*\{\s*width:\s*20px/);
});

test('paging arrows scroll the correct table by 80 percent of its viewport',()=>{
    const arrows = [],scrollers = new Map(),events=[];
    for(const id of ['materialScroll','partyScroll']){
        scrollers.set(id,{clientHeight:id==='materialScroll'?200:100,
            scrollBy:arg=>events.push({id,...arg})});
        for(const direction of ['-1','1']){
            arrows.push({dataset:{scrollTarget:id,scrollDirection:direction},
                addEventListener:(name,fn)=>{assert.equal(name,'click');this.action=fn;}});
        }
    }
    const buttons=arrows.map(b=>({...b,addEventListener(name,fn){this.action=fn;}}));
    const document={
        querySelectorAll:sel=>{assert.equal(sel,'[data-scroll-target]');return buttons;},
        getElementById:id=>scrollers.get(id)
    };
    new Function('document',js)(document);
    for(const b of buttons)b.action();
    assert.deepEqual(events,[
        {id:'materialScroll',top:-160,behavior:'smooth'},
        {id:'materialScroll',top:160,behavior:'smooth'},
        {id:'partyScroll',top:-80,behavior:'smooth'},
        {id:'partyScroll',top:80,behavior:'smooth'}
    ]);
});

test('1C settings can navigate between connection and exchange subpages',()=>{
    const settings = readFileSync(join(__dirname,'../static/js/settings.js'),'utf8');
    const begin = settings.indexOf('function renderOneC(){');
    const end = settings.indexOf('function renderCache(){',begin);
    assert.ok(begin>0 && end>begin);
    const snippet=settings.slice(begin,end);
    const body={innerHTML:'',buttons:[],querySelectorAll(selector){
        assert.equal(selector,'[data-onec-page]');
        return this.buttons;
    }};
    const controls=new Map(), field=(label,path)=>'<label data-field="'+path+'">'+label+'</label>';
    const button=(id,label)=>'<button id="'+id+'">'+label+'</button>';
    const el=id=>{
        if(!controls.has(id))controls.set(id,{});
        return controls.get(id);
    };
    let show;
    const boot = new Function('body','draft','field','button','el','status','render','esc','api','lock','probe','oneCPayload',
        'let oneCPage="connection",busy=false;'+snippet+'return renderOneC;');
    show=boot(body,{one_c:{password_set:false}},field,button,el,()=>{},()=>show(),v=>v,
        async()=>({ok:true}),()=>{},()=>{},()=>({}));
    show();
    assert.match(body.innerHTML,/Подключение/);
    assert.match(body.innerHTML,/data-field="one_c\.base_url"/);
    assert.match(body.innerHTML,/id="testOneC"/);
    assert.doesNotMatch(body.innerHTML,/data-field="one_c\.materials_refresh_interval_seconds"/);
    body.buttons=[
      {dataset:{oneCPage:'connection'},onclick:null},
      {dataset:{oneCPage:'exchange'},onclick:null}
    ];
    show();
    body.buttons[1].onclick();
    assert.match(body.innerHTML,/data-field="one_c\.materials_refresh_interval_seconds"/);
    assert.match(body.innerHTML,/id="refreshStages"/);
    assert.doesNotMatch(body.innerHTML,/data-field="one_c\.password"/);
    assert.doesNotMatch(body.innerHTML,/id="testOneC"/);
    assert.match(css,/\.raw-scroll-controls/);
});
