const assert = require('node:assert/strict');
const test = require('node:test');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');

const html = readFileSync(join(__dirname,'../templates/index.html'),'utf8');
const js = readFileSync(join(__dirname,'../static/js/raw_scroll.js'),'utf8');
const css = readFileSync(join(__dirname,'../static/css/workstation.css'),'utf8');

test('each raw list has a scrollbar directly between its touch arrows',()=>{
    for(const [id,label,tbody] of [
        ['materialScroll','номенклатуры сырья','materialBody'],
        ['partyScroll','партий сырья','partyBody'],
        ['journalScroll-in','журнала взвешиваний — вход','journalBody-in'],
        ['journalScroll-out','журнала взвешиваний — выход','journalBody-out']
    ]){
        const listStart = html.indexOf('id="'+id+'"');
        assert.ok(listStart>=0 && html.indexOf('id="'+tbody+'"',listStart)>listStart);
        const up = html.indexOf('data-scroll-target="'+id+'" data-scroll-direction="-1"',listStart);
        const track = html.indexOf('data-scroll-track="'+id+'"',up);
        const down = html.indexOf('data-scroll-target="'+id+'" data-scroll-direction="1"',track);
        assert.ok(up>listStart && track>up && down>track,'up → track → down, for '+id);
        assert.match(html.slice(track,down),/role="scrollbar" tabindex="0"/);
        assert.match(html.slice(track,down),/aria-valuenow="0"/);
        assert.match(html.slice(track,down),/class="raw-scroll-thumb"/);
    }
    assert.match(html,/js\/raw_scroll\.js/);
    assert.match(css,/\.raw-scroll-arrow\s*\{[^}]*min-height:\s*44px/);
    const refresh=css.match(/\.materials-refresh-btn\s*\{[^}]*\bwidth:\s*(\d+)px/);
    const scroll=css.match(/\.raw-scroll-controls\s*\{[^}]*\bflex:\s*0 0 (\d+)px/);
    assert.ok(refresh&&scroll,'refresh button and scrollbar width must be explicit');
    assert.equal(scroll[1],refresh[1],'all table scroll rails match refresh-materials button width');
    assert.match(css,/@media\(max-width:450px\)\s*\{\s*\.raw-scroll-controls\s*\{\s*flex-basis:46px;/);
    assert.match(css,/\.raw-scroll-track\s*\{/);
    assert.match(css,/\.raw-scroll-thumb\s*\{/);
    assert.match(css,/\.raw-list-layout > \.table-scroll::-webkit-scrollbar\s*\{[^}]*display:none/);
});

function fixture() {
    const listeners = (node) => {
        node.handlers={};
        node.addEventListener=(name,fn)=>{node.handlers[name]=fn;};
        node.emit=(name,event={})=>node.handlers[name]?.(event);
        return node;
    };
    const clamp=(n,max)=>Math.min(max,Math.max(0,n));
    const make = (name,clientHeight,scrollHeight) => {
        const events=[];
        const scroller=listeners({
            clientHeight,scrollHeight,scrollTop:0,firstElementChild:{},
            scrollBy({top,behavior}) {
                events.push({top,behavior});
                this.scrollTop=clamp(this.scrollTop+top,Math.max(0,this.scrollHeight-this.clientHeight));
                this.emit('scroll');
            }
        });
        const thumb={style:{}};
        const arrow=(direction)=>listeners({dataset:{scrollTarget:name,scrollDirection:String(direction)},disabled:false});
        const up=arrow(-1),down=arrow(1);
        const classes=new Set();
        const track=listeners({
            dataset:{scrollTrack:name},clientHeight:180,attrs:{},
            parentElement:{querySelectorAll:()=>[up,down]},
            querySelector:()=>thumb,
            classList:{toggle:(key,flag)=>flag?classes.add(key):classes.delete(key)},
            setAttribute(key,value){this.attrs[key]=value;},
            getBoundingClientRect:()=>({top:100}),
            setPointerCapture(id){this.pointer=id;},
            hasPointerCapture(id){return this.pointer===id;},
            releasePointerCapture(id){if(this.pointer===id)this.pointer=null;}
        });
        return {name,scroller,thumb,track,up,down,events,classes};
    };
    const a=make('materialScroll',200,1000),b=make('partyScroll',100,500);
    const journalIn=make('journalScroll-in',160,600),journalOut=make('journalScroll-out',160,900);
    const rows=[a,b,journalIn,journalOut],window=listeners({});
    const document={
        querySelectorAll:selector=>selector==='[data-scroll-track]'?rows.map(x=>x.track):[],
        getElementById:id=>rows.find(x=>x.name===id)?.scroller
    };
    new Function('document','window','ResizeObserver','MutationObserver',js)(document,window,undefined,undefined);
    return {a,b,journalIn,journalOut,window};
}

test('each arrow pages its own table by 80 percent of visible height',()=>{
    const f=fixture();
    f.a.down.emit('click');
    f.a.up.emit('click');
    f.b.down.emit('click');
    f.b.up.emit('click');
    assert.deepEqual(f.a.events,[{top:160,behavior:'smooth'},{top:-160,behavior:'smooth'}]);
    assert.deepEqual(f.b.events,[{top:80,behavior:'smooth'},{top:-80,behavior:'smooth'}]);
    assert.equal(f.a.scroller.scrollTop,0);
    assert.equal(f.b.scroller.scrollTop,0);
});

test('scrollbar thumb tracks scroll position and supports touch dragging',()=>{
    const f=fixture(),{track,scroller,thumb}=f.b;
    assert.equal(thumb.style.height,'36px');
    assert.equal(track.attrs['aria-valuenow'],'0');
    assert.equal(f.b.up.disabled,true);
    assert.equal(f.b.down.disabled,false);
    scroller.scrollTop=200;
    scroller.emit('scroll');
    assert.equal(track.attrs['aria-valuenow'],'50');
    assert.equal(thumb.style.top,'72px');
    const event=(clientY,target=thumb)=>({
        pointerId:7,pointerType:'touch',clientY,target,
        preventDefault(){}
    });
    track.emit('pointerdown',event(182));
    track.emit('pointermove',event(254));
    assert.equal(scroller.scrollTop,400);
    assert.equal(track.attrs['aria-valuenow'],'100');
    assert.equal(f.b.down.disabled,true);
    track.emit('pointerup',event(254));
    assert.equal(track.pointer,null);
    track.emit('pointerdown',event(101,track));
    assert.equal(scroller.scrollTop,0,'tapping top of track scrolls to start');
    track.emit('pointerup',event(101,track));
    assert.equal(f.b.up.disabled,true);
});

test('keyboard scrollbar controls and empty lists remain usable',()=>{
    const f=fixture(),{track,scroller}=f.a;
    const key=(value)=>{
        let prevented=false;
        track.emit('keydown',{key:value,preventDefault:()=>{prevented=true;}});
        return prevented;
    };
    assert.equal(key('End'),true);
    assert.equal(scroller.scrollTop,800);
    assert.equal(key('Home'),true);
    assert.equal(scroller.scrollTop,0);
    assert.equal(key('PageDown'),true);
    assert.equal(scroller.scrollTop,160);
    assert.equal(key('ArrowDown'),true);
    assert.equal(scroller.scrollTop,200);
    assert.equal(key('Escape'),false);
    scroller.scrollHeight=scroller.clientHeight;
    scroller.scrollTop=0;
    scroller.emit('scroll');
    assert.equal(track.attrs['aria-disabled'],'true');
    assert.equal(f.a.thumb.style.height,'180px');
    assert.equal(f.a.up.disabled,true);
    assert.equal(f.a.down.disabled,true);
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

test('journal rails scroll independently with the same arrows and draggable thumb',()=>{
    const f=fixture();
    f.journalIn.down.emit('click');
    assert.equal(f.journalIn.scroller.scrollTop,128);
    assert.equal(f.journalIn.events[0].behavior,'smooth');
    assert.equal(f.journalOut.scroller.scrollTop,0,'input rail must not move output');
    f.journalOut.down.emit('click');
    assert.equal(f.journalOut.scroller.scrollTop,128);
    f.journalOut.scroller.scrollTop=f.journalOut.scroller.scrollHeight-f.journalOut.scroller.clientHeight;
    f.journalOut.scroller.emit('scroll');
    assert.equal(f.journalOut.down.disabled,true);
    const css=readFileSync(join(__dirname,'../static/css/workstation.css'),'utf8');
    assert.match(css,/\.journal-list-layout > \.journal-table/);
    assert.match(css,/\.journal-actions-group/);
});
