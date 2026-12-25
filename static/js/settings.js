(() => {
'use strict';
const el=id=>document.getElementById(id), dialog=el('armSettingsDialog'), body=el('configBody'), keyboard=el('configKeyboard');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const sources={demo:'Ручной ввод',serial:'Прямое COM / USB',controller5:'Controller 5 / OLE',massagateway:'MassaGateway / WebSocket'};
const makers={massa_k:'Масса-К',tenso_m:'Тензо-М'};
const palette=['#1b629b','#23734f','#7751a3','#b45716','#a33535','#007c84','#455a64','#946a0a','#aa3973','#4d659d','#548126','#734d32'];
let draft=null,tab='one_c',systemPage='os',oneCPage='exchange',selected=0,busy=false,target=null,layout='en',shift=false,settingsRevision=0;
 let printerOptions=[],labelPreviewUrl=null;
function status(message,error=false){el('configStatus').textContent=message||'';el('configStatus').classList.toggle('error',error)}
async function api(path,method='GET',payload){
    const options={method,cache:'no-store',credentials:'same-origin',headers:{Accept:'application/json'}};
    if(method!=='GET'){options.headers['Content-Type']='application/json';options.headers['X-ARM-Settings']='1';options.body=JSON.stringify(payload)}
    const response=await fetch(path,options),data=await response.json();
    if(!response.ok)throw new Error(data.error||data.message||'HTTP '+response.status);
    return data;
}
function hideKeyboard(){keyboard.hidden=true;target=null}
function lock(value){
    busy=value;body.inert=value;
    for(const id of ['saveArmSettings','closeArmSettings','cancelArmSettings','configKeyboardToggle'])el(id).disabled=value||(id==='saveArmSettings'&&!draft);
    for(const b of el('configTabs').querySelectorAll('button'))b.disabled=value;
    if(value)hideKeyboard();
}
const get=path=>path.split('.').reduce((v,k)=>v?.[k],draft);
function set(path,value){const keys=path.split('.'),last=keys.pop();keys.reduce((v,k)=>v[k],draft)[last]=value}
function field(label,path,o={}){
    const value=get(path),type=o.type||'text',note=o.note?'<small>'+esc(o.note)+'</small>':'';
    const attrs=' data-field="'+esc(path)+'" data-kind="'+esc(type)+'"';
    if(type==='bool')return '<label class="config-check"><input type="checkbox"'+attrs+(value?' checked':'')+'><span>'+esc(label)+note+'</span></label>';
    let control;
    if(o.choices)control='<select'+attrs+'>'+o.choices.map(([k,t])=>'<option value="'+esc(k)+'"'+(String(k)===String(value)?' selected':'')+'>'+esc(t)+'</option>').join('')+'</select>';
    else control='<input type="'+(type==='password'?'password':'text')+'" inputmode="none" autocomplete="'+(type==='password'?'new-password':'off')+'" spellcheck="false"'+attrs+' value="'+esc(value)+'" placeholder="'+esc(o.placeholder||'')+'"'+(o.readonly?' readonly':'')+'>';
    return '<label class="config-field'+(o.wide?' wide':'')+'"><span>'+esc(label)+'</span>'+control+note+'</label>';
}
const section=title=>'<h3 class="config-section-title">'+esc(title)+'</h3>';
const button=(id,label,cls='')=>'<button type="button" id="'+id+'" class="'+cls+'">'+esc(label)+'</button>';
function scaleTemplate(base,source,maker='massa_k'){
    const next={id:base.id,name:base.name,color:base.color,source};
    if(source==='demo')return next;
    next.stabilization={mode:'hardware',tolerance_g:100,window_seconds:2,min_samples:5,...base.stabilization};
    next.manufacturer=source==='controller5'?'tenso_m':maker;
    if(source==='serial'){
        next.serial={port:'',baudrate:maker==='massa_k'?57600:9600,bytesize:8,parity:'N',stopbits:1,read_timeout:0.8,write_timeout:0.3};
        next.protocol=maker==='massa_k'?{name:'massa_k_1c',weight_mode:'division',units_verified:false}:{name:'tenso_m',model:'tv003_05n',address:1,crc:true,expected_channel:1,division_g:'100',units_verified:false};
    }else if(source==='controller5'){
        next.controller5={prog_id:'Controller.ScAuto',controller_address:0,controller_channel:2,attach_only:true,timeout:2,weight_decimals:1,max_abs_weight_kg:'500',units_verified:false};
    }else next.gateway={url:'',scale_id:''};
    return next;
}
function scaleFields(s,p){
    const f=(label,key,o)=>field(label,p+'.'+key,o),int=(l,k)=>f(l,k,{type:'int'}),num=(l,k)=>f(l,k,{type:'number'}),bool=(l,k,note)=>f(l,k,{type:'bool',note});
    let result=f('Наименование','name',{wide:true})+f('Источник данных','source',{choices:Object.entries(sources),wide:true})+
        '<div class="config-color wide">'+f('Цвет #RRGGBB','color')+'<div class="color-swatches">'+palette.map(c=>'<button type="button" class="color-swatch'+(s.color===c?' active':'')+'" style="--swatch:'+c+'" data-color="'+c+'" aria-label="Цвет '+c+'" aria-pressed="'+(s.color===c)+'"></button>').join('')+'</div></div>';
    if(s.source==='demo')return result+'<p class="config-note wide">Масса вводится вручную касанием индикатора на основном экране. Взвешивание сохраняется в SQLite.</p>';
    result+=f('Производитель','manufacturer',{choices:s.source==='controller5'?[['tenso_m','Тензо-М']]:Object.entries(makers),wide:true});
    if(s.source==='serial'){
        result+=section('Последовательный порт')+f('Порт ОС','serial.port',{placeholder:'COM5 / /dev/ttyUSB0'})+int('Скорость, бод','serial.baudrate')+
            f('Биты данных','serial.bytesize',{type:'int',choices:[5,6,7,8].map(v=>[v,v])})+
            f('Чётность','serial.parity',{choices:[['N','Нет'],['E','Чётная'],['O','Нечётная'],['M','Mark'],['S','Space']]})+
            f('Стоп-биты','serial.stopbits',{type:'number',choices:[[1,'1'],[1.5,'1,5'],[2,'2']]})+num('Таймаут чтения, с','serial.read_timeout')+num('Таймаут записи, с','serial.write_timeout')+section('Прикладной протокол');
        if(s.manufacturer==='massa_k')result+=f('Протокол','protocol.name',{choices:[['massa_k_1c','Масса-К · 1С (A0)']]})+f('Масштаб веса','protocol.weight_mode',{choices:[['division','Количество делений'],['grams','Граммы']]})+bool('Единицы и масштаб проверены на весах','protocol.units_verified');
        else result+=f('Протокол','protocol.name',{choices:[['tenso_m','Тензо-М · C2']]})+f('Модель','protocol.model',{choices:[['tv003_05n','ТВ-003/05Н'],['tv003_05d','ТВ-003/05Д'],...(!['tv003_05n','tv003_05d'].includes(s.protocol.model)?[[s.protocol.model,s.protocol.model+' (не проверен)']]:[])]})+int('Адрес терминала (1–127)','protocol.address')+int('Ожидаемый канал (1)','protocol.expected_channel')+f('Цена деления, г','protocol.division_g')+bool('Проверка CRC','protocol.crc','Отключать только в подтверждённом режиме без CRC.')+bool('Единицы проверены на весах','protocol.units_verified');
    }else if(s.source==='controller5'){
        result+=section('Controller 5 · только Windows')+f('OLE ProgID','controller5.prog_id',{readonly:true})+int('Адрес Controller','controller5.controller_address')+
            f('Канал Controller','controller5.controller_channel',{type:'int',choices:[[1,'1'],[2,'2']]})+num('Таймаут, с','controller5.timeout')+int('Десятичных знаков','controller5.weight_decimals')+f('Максимальный модуль веса, кг','controller5.max_abs_weight_kg')+bool('Только уже запущенный Controller','controller5.attach_only')+bool('Единицы проверены на весах','controller5.units_verified');
    }else result+=section('Сетевой шлюз')+f('WebSocket URL шлюза','gateway.url',{placeholder:'ws://127.0.0.1:8765',wide:true})+f('ID весов в MassaGateway','gateway.scale_id',{placeholder:'scale_01',wide:true});
    return result+'<p class="config-note wide">Значения по умолчанию — примеры из ТЗ. Сверьте с оборудованием. Доступно чтение Масса-К 1С, Тензо-М C2 (ТВ-003/05Н, ТВ-003/05Д), MassaGateway и Controller 5 (Windows с pywin32). Проверьте на реальном оборудовании.</p>';
}
function renderScales(){
    const s=draft.scales[selected],p='scales.'+selected,choices=draft.scales.map(item=>[item.id,item.name]);
    if(s.source!=='demo')s.stabilization={mode:'hardware',tolerance_g:100,window_seconds:2,min_samples:5,...s.stabilization};
    const stabilization=s.source==='demo'?'':section('Стабилизация веса')+
        field('Режим стабилизации',p+'.stabilization.mode',{wide:true,choices:[['hardware','Аппаратная'],['software','Программная'],['combined','Комбинированная']]})+
        field('Допустимый разброс, г',p+'.stabilization.tolerance_g',{type:'int'})+
        field('Период наблюдения, с',p+'.stabilization.window_seconds',{type:'number'})+
        field('Минимум показаний',p+'.stabilization.min_samples',{type:'int'})+
        '<p class="config-note wide">Программный режим контролирует разброс за период и отклонение от последнего стабильного веса. Комбинированный режим также учитывает аппаратный признак. Для учётных весов проверьте допустимость программного режима.</p>';
    const list=draft.scales.map((item,i)=>{
        const color=/^#[0-9a-f]{6}$/i.test(item.color)?item.color:'#68716a';
        return '<button type="button" class="config-scale-item'+(i===selected?' active':'')+'" data-scale-index="'+i+'" aria-pressed="'+(i===selected)+'"><i style="--swatch:'+color+'"></i><span><strong>'+esc(item.name||item.id)+'</strong><small>'+esc(sources[item.source])+'</small></span></button>';
    }).join('');
    body.innerHTML='<div class="config-scales"><aside class="config-scale-list">'+section('Весы рабочего места')+list+button('addScale','+ Добавить весы')+
        '<div class="config-defaults">'+section('Весы по умолчанию')+field('Вход сырья','default_scales.in',{choices})+field('Выход ГП','default_scales.out',{choices})+'</div></aside>'+
        '<div class="config-editor"><div class="config-editor-head"><h3>'+esc(s.name||'Весы')+'</h3><small>ID: '+esc(s.id)+'</small></div><div class="config-fields">'+scaleFields(s,p)+stabilization+'</div><div class="config-probes">'+button('testScale','Проверить весы')+(s.source==='serial'?button('reconnectScale','Переподключить весы'):'')+button('removeScale','Удалить весы','danger')+'</div></div></div>';
    el('removeScale').disabled=draft.scales.length<=1;el('addScale').disabled=draft.scales.length>=32;
    el('addScale').onclick=()=>{
        const used=new Set(draft.scales.map(s=>s.color.toLowerCase()));let color=palette.find(c=>!used.has(c));
        if(!color)do{color='#'+Math.floor(Math.random()*0x999999).toString(16).padStart(6,'0')}while(used.has(color));
        draft.scales.push({id:'scale_'+Date.now().toString(36)+'_'+Math.random().toString(36).slice(2,8),name:'Весы '+(draft.scales.length+1),color,source:'demo'});
        selected=draft.scales.length-1;render();
    };
    el('removeScale').onclick=()=>{
        if(draft.scales.length<=1)return;
        const removed=draft.scales.splice(selected,1)[0];selected=Math.min(selected,draft.scales.length-1);
        for(const kind of ['in','out'])if(draft.default_scales[kind]===removed.id)draft.default_scales[kind]=draft.scales[0].id;
        status('Весы исключены из списка. Изменения вступят в силу после сохранения.');render();
    };
    el('testScale').onclick=()=>probe('scale',draft.scales[selected]);
    if(el('reconnectScale'))el('reconnectScale').onclick=async()=>{
        if(busy)return;
        lock(true);status('Запрашиваем переподключение сохранённых весов…');
        try{
            const result=await api('/api/settings/reconnect-scale','POST',{id:draft.scales[selected].id});
            status(result.message+' Используются сохранённые параметры подключения.');
        }catch(error){status(error.message,true)}
        finally{lock(false)}
    };
}
function oneCPayload(){const d={...draft.one_c};delete d.password_set;return d}
function renderOneC(){
    let fields,actions,note;
    if(oneCPage==='connection'){
        fields=field('Корневой URL HTTP-сервиса','one_c.base_url',{placeholder:'https://server/base/hs/arm',wide:true})+
            field('Пользователь HTTP Basic','one_c.username',{wide:true})+
            field('Пароль','one_c.password',{type:'password',wide:true,placeholder:draft.one_c.password_set?'Пароль сохранён. Введите новый для замены.':'Введите пароль'})+
            field('Код сотрудника (User, необязательно)','one_c.user_code',{wide:true,placeholder:'Оставьте пустым, если не используется'})+
            field('Таймаут HTTP, с','one_c.timeout',{type:'number'})+
            field('Удалить сохранённый пароль','one_c.clear_password',{type:'bool'});
        actions=button('testOneC','Проверить связь');
        note='HTTP POST /work/obvalka. HTTP Basic — техническая учётная запись, User — код сотрудника. Для пароля используйте HTTPS. Проверка отправляет Ping.';
    }else{
        fields=field('Выгружать','one_c.export_enabled',{type:'bool',wide:true})+
            field('Периодичность ApplyOperation, с','one_c.apply_retry_seconds',{type:'int',wide:true})+
            field('Периодичность GetOperationStatus, с','one_c.status_retry_seconds',{type:'int',wide:true})+
            field('Начало производственного дня (HH:mm:ss)','one_c.production_day_start',{
            placeholder:'00:00:00',wide:true,note:'До GetIdentity используется местное время сервера; после — часовой пояс и начало дня из 1С.'})+
            field('Таймаут обновления GetMaterials, с','one_c.materials_refresh_interval_seconds',{
            type:'int',wide:true,note:'0 — только ручное обновление. От 30 до 86400 с — автообновление, пока открыт основной экран. Вся партия этапов запрашивается заново.'})+
            field('Минимальный остаток, кг','one_c.min_stock_kg',{
            type:'number',wide:true,note:'По умолчанию 20 кг. Сырьё и партии с суммарным остатком меньше указанного значения скрываются; нулевой порог отключает скрытие.'});
        actions=button('refreshStages','Обновить этапы');
        note='Сначала обновите этапы из 1С. Ручное обновление сырья — значок справа от заголовка «Вход сырья» на основном экране. Таймаут начинает действовать после сохранения настроек.';
    }
    body.innerHTML='<div class="config-single"><h3>'+(oneCPage==='connection'?'Подключение 1С':'Обмен 1С')+'</h3>'+
        (oneCPage==='exchange'?'<div class="config-probes">'+actions+'</div>':'')+
        '<div class="config-fields">'+fields+'</div>'+(oneCPage==='connection'?'<div class="config-probes">'+actions+'</div>':'')+
        '<p class="config-note">'+esc(note)+'</p></div>';
    if(oneCPage==='connection'){
        el('testOneC').onclick=()=>probe('one-c',oneCPayload());
    }else{
        el('refreshStages').onclick=async()=>{
            if(busy)return;
            lock(true);status('Запрашиваем этапы из сохранённого подключения к 1С…');
            try{
                const result=await api('/api/settings/refresh-stages','POST',{});
                status(result.message||'Обновление завершено.',!result.ok);
            }catch(e){status(e.message,true)}finally{lock(false)}
        };
    }
}
async function previewLabel(){
    const img=el('labelPreviewImage'),message=el('labelPreviewStatus');
    if(!img||busy)return;
    message.textContent='Создание образца этикетки…';
    try{
        const response=await fetch('/api/settings/label-preview',{
            method:'POST',cache:'no-store',credentials:'same-origin',
            headers:{'Content-Type':'application/json','X-ARM-Settings':'1'},
            body:JSON.stringify(draft.label_printing)
        });
        if(!response.ok){
            const data=await response.json();
            throw new Error(data.error||'Не удалось построить макет.');
        }
        const blob=await response.blob(),next=URL.createObjectURL(blob);
        if(labelPreviewUrl)URL.revokeObjectURL(labelPreviewUrl);
        labelPreviewUrl=next;img.src=next;img.hidden=false;
        message.textContent='Образец с тестовыми данными. Проверяйте печать на реальном принтере.';
    }catch(error){message.textContent=error.message}
}
const labelLayoutKeys=['width_mm','height_mm','gap_mm','dpi','page_rotation','layout'];
async function saveLabelLayout(){
    if(busy)return;
    lock(true);
    try{
        const data=Object.fromEntries(labelLayoutKeys.map(k=>[k,draft.label_printing[k]]));
        const validated=await api('/api/settings/label-layout/validate','POST',data);
        const file={format:'arm-obvalka-label-layout',version:1,data:validated};
        const url=URL.createObjectURL(new Blob([JSON.stringify(file,null,2)],{type:'application/json'}));
        const a=document.createElement('a');a.href=url;a.download='arm-label-layout.json';
        document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
        status('Макет подготовлен для сохранения в файл.');
    }catch(e){status(e.message,true)}finally{lock(false)}
}
async function loadLabelLayout(file){
    if(!file||busy)return;
    lock(true);
    try{
        if(file.size>131072)throw new Error('Файл макета слишком большой (максимум 128 КБ).');
        const parsed=JSON.parse(await file.text());
        if(parsed?.format!=='arm-obvalka-label-layout'||parsed.version!==1)
            throw new Error('Неподдерживаемый формат файла макета.');
        const validated=await api('/api/settings/label-layout/validate','POST',parsed.data);
        if(!window.confirm('Заменить текущий макет этикетки содержимым файла?'))return;
        for(const k of labelLayoutKeys)draft.label_printing[k]=validated[k];
        if(labelPreviewUrl){URL.revokeObjectURL(labelPreviewUrl);labelPreviewUrl=null}
        renderMarking();
        status('Макет загружен. Проверьте предпросмотр и нажмите «Сохранить» для применения.');
    }catch(e){status('Не удалось загрузить макет: '+e.message,true)}finally{lock(false)}
}
function renderMarking(){
    const exampleGtin='04601234567894', exampleDate='261214', exampleWeight='012345';
    const sample={GTIN:exampleGtin,YYMMDD:exampleDate,WEIGHT6:exampleWeight};
    const expand=template=>String(template||'').replace(/\{(GTIN|YYMMDD|WEIGHT6)\}/g,(_,key)=>sample[key]);
    const printers=typeof printerOptions==='undefined'?[]:printerOptions;
    const configured=draft.label_printing?.printer||'';
    const choices=[['','— Не выбран —'],...printers.map(x=>[x,x])];
    if(configured&&!printers.includes(configured))choices.push([configured,configured+' (не найден в системе)']);
    const names={title:'Заголовок',product:'Наименование продукции',weight:'Масса',
        batch:'Номер партии',date:'Дата производства',barcode:'GS1-128'};
    const alignOptions=[['left','Слева'],['center','По центру'],['right','Справа']];
    const layout=draft.label_printing?.layout||{};
    const edits=Object.keys(names).filter(k=>layout[k]).map(k=>{
        const prefix='label_printing.layout.'+k+'.';
        const barcode=k==='barcode';
        let extra='';
        if(k==='title')extra=field('Источник заголовка',prefix+'source',{
            choices:[['static','Как сейчас: Готовая продукция / Вход сырья'],
                     ['stage_name','Наименование производственного этапа']],wide:true});
        if(k==='product')extra=field('Наименование',prefix+'source',{
            choices:[['name','Name (краткое)'],['full_name','FullName (полное)']],wide:true});
        if(k==='weight')extra=field('Единицы массы',prefix+'unit',{
            choices:[['kg','кг'],['g','г']]})+
            field('Знаков после запятой (0–6)',prefix+'decimals',{type:'int'});
        if(k==='date')extra=field('Шаблон даты',prefix+'format',{
            wide:true,placeholder:'%d.%m.%Y',note:'Поддерживаются %d, %m, %Y, %y, %H (часы), %M (минуты), %S (секунды). Время регистрации взвешивания. Без подписи «Дата:».'});
        return '<div class="label-layout-field">'+
            '<h4>'+names[k]+'</h4><div class="config-fields">'+
            field('Показывать',prefix+'enabled',{type:'bool'})+
            field('Позиция X, мм',prefix+'x_mm',{type:'int'})+
            field('Позиция Y, мм',prefix+'y_mm',{type:'int'})+
            (barcode?
                field('Ширина области, мм',prefix+'w_mm',{type:'int'})+
                field('Высота штрихов, мм',prefix+'height_mm',{type:'int'})+
                field('Поворот штрихкода',prefix+'rotation',{type:'int',choices:[[0,'0°'],[90,'90° (вертикально)']]}):
                field('Ширина поля, мм',prefix+'w_mm',{type:'int'})+
                field('Размер шрифта, pt',prefix+'font_pt',{type:'int'})+
                field('Строк не более',prefix+'max_lines',{type:'int'})+
                field('Жирный шрифт',prefix+'bold',{type:'bool'}))+
            field('Выравнивание',prefix+'align',{choices:alignOptions})+
            extra+
            '</div></div>';
    }).join('');
    const fixed=Array.isArray(layout.fixed_texts)?layout.fixed_texts:[];
    const custom=fixed.map((_,i)=>{
        const prefix='label_printing.layout.fixed_texts.'+i+'.';
        return '<div class="label-layout-field">'+
            '<div class="label-layout-heading"><h4>Надпись №'+(i+1)+'</h4>'+
            '<button type="button" class="label-remove-text" data-fixed-remove="'+i+
            '" aria-label="Удалить надпись №'+(i+1)+'">Удалить</button></div>'+
            '<div class="config-fields">'+
            field('Текст надписи',prefix+'text',{wide:true,note:'Для переноса строки используйте \\n.'})+
            field('Показывать',prefix+'enabled',{type:'bool'})+
            field('Позиция X, мм',prefix+'x_mm',{type:'int'})+
            field('Позиция Y, мм',prefix+'y_mm',{type:'int'})+
            field('Ширина поля, мм',prefix+'w_mm',{type:'int'})+
            field('Размер шрифта, pt',prefix+'font_pt',{type:'int'})+
            field('Строк не более',prefix+'max_lines',{type:'int'})+
            field('Выравнивание',prefix+'align',{choices:alignOptions})+
            field('Жирный шрифт',prefix+'bold',{type:'bool'})+
            '</div></div>';
    }).join('');
    body.innerHTML='<div class="config-single"><h3>Печать этикеток</h3>'+
        '<p class="config-note">TSC MB240T (203 dpi) и принтеры АТОЛ, установленные в Windows/Linux. Выбирается очередь ОС — USB и сетевые принтеры отображаются одинаково. <strong>Для TSC MB240T рекомендуется режим TSPL2 / RAW с 203 dpi:</strong> он не масштабирует этикетку, даже если установленный драйвер Windows сообщает 600 dpi. Для АТОЛ используйте режим системного драйвера с фактическим DPI устройства.</p>'+
        '<div class="config-fields">'+
        section('Системный принтер и параметры бумаги')+
        field('Принтер для печати','label_printing.printer',{wide:true,choices})+
        field('Режим вывода','label_printing.mode',{choices:[['driver','Через драйвер системы (TSC / АТОЛ)'],['tspl','TSPL2 / RAW (только совместимые TSC)']]})+
        field('Печать сразу после взвешивания ГП','label_printing.auto_print',{
            type:'bool',note:'Только новые записи выхода ГП. Вход сырья автоматически не печатается.'})+
        field('Количество копий','label_printing.copies',{type:'int'})+
        field('Ширина этикетки, мм','label_printing.width_mm',{type:'int'})+
        field('Высота этикетки, мм','label_printing.height_mm',{type:'int'})+
        field('Промежуток между этикетками, мм','label_printing.gap_mm',{type:'int'})+
        field('Разрешение принтера, dpi','label_printing.dpi',{type:'int',choices:[[203,'203 dpi'],[300,'300 dpi']]})+
        field('Поворот всей готовой этикетки','label_printing.page_rotation',{
            type:'int',choices:[[0,'0°'],[90,'90°'],[180,'180°'],[270,'270°']],
            note:'Сначала макет строится строго в заданных размерах «Ширина × Высота», затем готовая этикетка поворачивается без масштабирования. При 90°/270° размеры результата меняются местами.'})+
        section('Правила формирования партии и итогового ШК')+
        field('Номер партии готовой продукции','product_marking.batch_template',{
            wide:true,note:'(01){GTIN}(11){YYMMDD} — 14 цифр GTIN и дата ГГММДД.'})+
        field('ШК взвешенной продукции','product_marking.barcode_template',{
            wide:true,note:'(01){GTIN}(11){YYMMDD}(3103){WEIGHT6} — масса в граммах.'})+
        '</div><div class="config-probes"><div class="config-note">'+
        '<strong>Пример партии:</strong> <code>'+esc(expand(draft.product_marking.batch_template))+'</code><br>'+
        '<strong>Пример ШК (12,345 кг):</strong> <code>'+esc(expand(draft.product_marking.barcode_template))+'</code></div></div>'+
        '<h3>Конструктор фиксированного макета</h3>'+
        '<div class="config-probes">'+button('saveLabelLayout','Сохранить макет в файл')+button('loadLabelLayout','Загрузить макет из файла')+
        '<input type="file" id="labelLayoutFile" accept=".json,application/json" hidden></div>'+
        '<p class="config-note">Файл содержит размеры бумаги, DPI, поворот и все поля макета. Настройки принтера и правила формирования ШК не изменяются.</p>'+
        '<p class="config-note">Координаты всегда относятся к исходному макету «Ширина × Высота» (например, 57×80 мм), независимо от поворота. Настройка «Поворот всей готовой этикетки» действует только после полного формирования макета. При 90°/270° готовое изображение будет 80×57 мм, без изменения масштаба. Для печати рулон и драйвер должны поддерживать итоговую ширину. Шрифт и выравнивание настраиваются отдельно для каждой надписи. Номер партии и дата печатаются без подписей. Поворот GS1-128 не меняет порядок данных штрихкода.</p>'+
        '<div class="label-layout-editor"><div class="label-layout-fields">'+edits+
        '<h3>Фиксированные надписи</h3>'+
        '<p class="config-note">Надписи могут содержать произвольный текст и не зависят от данных 1С.</p>'+
        custom+
        '<button type="button" id="labelAddFixedText" data-fixed-add="1">+ Добавить надпись</button>'+
        '</div>'+
        '<div class="label-layout-preview"><button type="button" id="labelPreviewBtn">Обновить предпросмотр</button>'+
        '<img id="labelPreviewImage" alt="Предварительный вид этикетки" hidden>'+
        '<p id="labelPreviewStatus" role="status">Нажмите «Обновить предпросмотр».</p></div></div>'+
        '<p class="config-note">Сохранение макета не меняет GS1-данные старых взвешиваний. Для вновь созданных записей сохраняются также имена этапа и FullName для повторной печати.</p></div>';
    if(typeof el==='function'){
        const button=el('labelPreviewBtn');
        if(button)button.onclick=previewLabel;
        el('saveLabelLayout').onclick=saveLabelLayout;
        el('loadLabelLayout').onclick=()=>el('labelLayoutFile').click();
        el('labelLayoutFile').onchange=e=>{const file=e.target.files[0];e.target.value='';loadLabelLayout(file)};
    }
}
function renderSystem(){
    body.innerHTML='<div class="config-single"><h3>Система</h3>'+
        '<p class="config-note">ОС относится ко всему АРМ, а не к отдельному принтеру. Печать всегда использует фактическую ОС компьютера с Flask и установленные на нём системные очереди. Выбор служит для общей конфигурации развертывания.</p>'+
        '<div class="config-fields">'+
        field('Операционная система сервера','system.os',{wide:true,choices:[
            ['auto','Определить автоматически'],['windows','Windows'],['linux','Linux']]})+
        '</div><p class="config-note">Устанавливайте драйверы и настраивайте размеры носителя в операционной системе. Автоматический вариант рекомендован при переносе приложения между Windows и Linux.</p></div>';
}
function renderCache(){
    body.innerHTML='<div class="config-single"><h3>Локальная база SQLite</h3><p class="config-note">Журнал, очередь операций и справочники хранятся в instance/arm_outbox.sqlite3.</p><div class="config-fields">'+
        field('Ожидание освобождения базы, мс','cache.busy_timeout_ms',{type:'int'})+
        section('Очистка журналов взвешивания')+field('Автоматически очищать доставленные записи','cache.journal_cleanup_enabled',{type:'bool'})+
        field('Хранить доставленные записи, календарных дней (включая текущий)','cache.journal_retention_days',{type:'int',wide:true,note:'1 — удалить доставленные записи предыдущих дней; недоставленные не удаляются.'})+
        '</div><div class="config-probes">'+button('testCache','Проверить SQLite')+'</div><p class="config-note">Проверка открывает постоянный журнал и очередь. Очистка действует при обновлении журнала; записи текущего дня и операции без подтверждения доставки не удаляются.</p></div>';
    body.insertAdjacentHTML('beforeend','<div class="config-single"><h3>Ручная очистка данных</h3><p class="config-note">Перед удалением создаётся резервная копия. Данные в 1С не удаляются.</p><div class="config-probes">'+button('clearJournal','Очистить журнал')+button('clearAll','Полная очистка')+'</div></div>');
    el('testCache').onclick=()=>probe('cache',draft.cache);
    el('clearJournal').onclick=()=>clearLocalData(false);
    el('clearAll').onclick=()=>clearLocalData(true);
}
async function clearLocalData(full){
    if(busy)return;
    lock(true);status('Проверка данных SQLite…');
    try{
        const url='/api/settings/clear-journal';
        const preview=await api(url,'POST',{full,apply:false});
        const pending=preview.before.unconfirmed_operations;
        const counts=Object.entries(preview.rows_to_clear).map(([name,count])=>name+': '+count).join('\n');
        const token=full?'CLEAR-ALL':'CLEAR-JOURNAL';
        const warning=(full?'Полная очистка рабочих данных':'Очистка журнала и очереди')+
            '\nВзвешиваний: '+(preview.rows_to_clear.weighings||0)+
            '\nНеподтверждённых операций: '+pending+
            '\n'+counts+'\nБудет создана резервная копия. Данные в 1С не удаляются.';
        if(!window.confirm(warning)){status('Очистка отменена.');return}
        const discard=pending>0&&window.confirm('Удалить '+pending+' неподтверждённых операций без отправки в 1С?');
        if(pending&&!discard){status('Очистка отменена.');return}
        status('Создание резервной копии и очистка…');
        const result=await api(url,'POST',{full,apply:true,confirm:token,discard_pending:discard});
        status(result.message+' Резервная копия: '+result.backup);
        await window.refreshArmJournal?.();
    }catch(e){status(e.message,true)}finally{lock(false)}
}
function render(){
    hideKeyboard();
    for(const b of el('configTabs').querySelectorAll('button'))b.setAttribute('aria-pressed',String(b.dataset.tab===tab));
    if(!draft){body.textContent='Загрузка настроек…';return}
    if(tab==='system'){
        if(systemPage==='scales')renderScales();
        else if(systemPage==='cache')renderCache();
        else if(systemPage==='connection'){oneCPage='connection';renderOneC()}
        else renderSystem();
        const nav=document.createElement('nav');
        nav.className='one-c-pages';nav.setAttribute('aria-label','Разделы системы');
        nav.innerHTML=[['os','Система'],['scales','Весы'],['connection','Подключение 1С'],['cache','SQLite']].map(([id,label])=>'<button type="button" data-system-page="'+id+'" aria-pressed="'+(systemPage===id)+'">'+label+'</button>').join('');
        body.prepend(nav);
        nav.querySelectorAll('button').forEach(b=>b.onclick=()=>{if(!busy){systemPage=b.dataset.systemPage;status('');render()}});
    }else if(tab==='one_c'){oneCPage='exchange';renderOneC()}
    else if(tab==='marking')renderMarking();
}
async function probe(name,data){
    if(busy)return;
    lock(true);status('Проверка выполняется…');
    try{
        const r=await api('/api/settings/test/'+name,'POST',data);
        const details=r.weight_kg==null?'':' Показание: '+r.weight_kg+' кг; стабильность: '+(r.stable==null?'неизвестна':r.stable?'да':'нет')+'; свежесть: '+r.freshness+'; перегруз: '+(r.overload==null?'неизвестен':r.overload?'да':'нет')+'; физическое время: '+(r.sample_time_known?'известно':'неизвестно')+'.';
        status(r.message+details,!r.ok);
        if(name==='one-c')window.showOneCResponse?.(r);
    }catch(e){status(e.message,true)}finally{lock(false)}
}
function typedValue(c){
    const kind=c.dataset.kind;if(kind==='bool')return c.checked;
    if(kind==='int'||kind==='number'){
        const value=c.value.trim().replace(',','.');if(!value)return null;
        const parsed=Number(value);return Number.isFinite(parsed)&&(kind!=='int'||Number.isInteger(parsed))?parsed:null;
    }return c.value;
}
body.addEventListener('input',e=>{const c=e.target.closest('[data-field]');if(c&&c.tagName!=='SELECT'&&c.type!=='checkbox')set(c.dataset.field,typedValue(c))});
body.addEventListener('change',e=>{
    const c=e.target.closest('[data-field]');if(!c)return;
    const path=c.dataset.field,value=typedValue(c);
    if(path==='scales.'+selected+'.source'||path==='scales.'+selected+'.manufacturer'){
        const current=draft.scales[selected];draft.scales[selected]=scaleTemplate(current,path.endsWith('.source')?value:current.source,path.endsWith('.manufacturer')?value:current.manufacturer);render();
    }else set(path,value);
});
body.addEventListener('click',e=>{
    const add=e.target.closest('[data-fixed-add]'),remove=e.target.closest('[data-fixed-remove]');
    if(tab==='marking'&&!busy&&draft?.label_printing?.layout){
        const fixed=draft.label_printing.layout.fixed_texts;
        if(add){
            fixed.push({enabled:true,text:'Новая надпись',x_mm:2,y_mm:70,
                w_mm:32,font_pt:8,max_lines:1,align:'left',bold:false});
            renderMarking();return;
        }
        if(remove){
            const index=Number(remove.dataset.fixedRemove);
            if(Number.isInteger(index)&&index>=0&&index<fixed.length){
                fixed.splice(index,1);renderMarking();
            }
            return;
        }
    }
    const row=e.target.closest('[data-scale-index]'),swatch=e.target.closest('[data-color]');
    if(row){selected=Number(row.dataset.scaleIndex);render()}else if(swatch){draft.scales[selected].color=swatch.dataset.color;render()}
});
el('configTabs').addEventListener('click',e=>{const b=e.target.closest('[data-tab]');if(b&&!busy&&draft){tab=b.dataset.tab;status('');render()}});
function showKeyboard(input){
    if(!input||input.readOnly||input.disabled||busy)return;
    target=input;keyboard.hidden=false;renderKeyboard();input.scrollIntoView({block:'nearest'});
}
function renderKeyboard(){
    const rows=layout==='ru'?['1234567890','йцукенгшщзхъ','фывапролджэ','ячсмитьбюё']:
        layout==='sym'?['1234567890','@:/.-_\\?=&%+','#[]{}()!$^*','~'+String.fromCharCode(96)+'|<>,;'+String.fromCharCode(39,34)]:
        ['1234567890','qwertyuiop','asdfghjkl','zxcvbnm'];
    keyboard.innerHTML=rows.map(row=>'<div class="key-row">'+Array.from(row).map(ch=>{const v=shift?ch.toUpperCase():ch;return '<button type="button" data-key="'+esc(v)+'">'+esc(v)+'</button>'}).join('')+'</div>').join('')+
        '<div class="key-row keyboard-controls">'+[['lang','EN / RU'],['sym','#+='],['shift','↑ Shift'],['space','Пробел'],['back','⌫'],['clear','Очистить'],['hide','Скрыть']].map(([k,l])=>'<button type="button" data-action="'+k+'">'+esc(l)+'</button>').join('')+'</div>';
}
const textInput='input[data-field]:not([type="checkbox"]):not([readonly])';
let lastFocusedInput=null;
// Selecting a field must not open the on-screen keyboard implicitly.
// If the operator has already opened it, follow the newly focused field.
body.addEventListener('focusin',e=>{
    if(e.target.matches(textInput)){
        lastFocusedInput=e.target;
        if(!keyboard.hidden)target=e.target;
    }
});
keyboard.addEventListener('pointerdown',e=>{if(e.target.closest('button'))e.preventDefault()});
keyboard.addEventListener('click',e=>{
    const b=e.target.closest('button');if(!b||!target||!target.isConnected)return;
    const action=b.dataset.action;
    if(action==='hide')return hideKeyboard();
    if(action==='lang'){layout=layout==='ru'?'en':'ru';return renderKeyboard()}
    if(action==='sym'){layout=layout==='sym'?'en':'sym';return renderKeyboard()}
    if(action==='shift'){shift=!shift;return renderKeyboard()}
    const input=target,start=input.selectionStart??input.value.length,end=input.selectionEnd??start;
    if(action==='clear')input.value='';
    else if(action==='back')input.setRangeText('',start===end?Math.max(0,start-1):start,end,'end');
    else input.setRangeText(action==='space'?' ':b.dataset.key,start,end,'end');
    input.dispatchEvent(new Event('input',{bubbles:true}));input.focus({preventScroll:true});
});
el('configKeyboardToggle').onclick=()=>{
    if(!keyboard.hidden)return hideKeyboard();
    const input=lastFocusedInput?.isConnected&&!lastFocusedInput.readOnly&&!lastFocusedInput.disabled
        ?lastFocusedInput:body.querySelector(textInput);
    if(input){input.focus();showKeyboard(input)}
};
async function openSettings(){
    if(dialog.open||busy)return;
    draft=null;tab='one_c';systemPage='os';oneCPage='exchange';selected=0;window.pauseScalePolling(true);dialog.showModal();render();lock(true);status('');
    try{draft=await api('/api/settings');draft.one_c.password='';draft.one_c.clear_password=false;try{printerOptions=(await api('/api/settings/label-printers')).printers||[]}catch(_){printerOptions=[]}render()}
    catch(e){body.textContent='Настройки недоступны.';status(e.message,true)}finally{lock(false)}
}
function closeSettings(){if(!busy){hideKeyboard();lastFocusedInput=null;if(labelPreviewUrl){URL.revokeObjectURL(labelPreviewUrl);labelPreviewUrl=null}draft=null;body.textContent='';dialog.close();window.pauseScalePolling(false)}}
el('openArmSettings').onclick=openSettings;el('closeArmSettings').onclick=closeSettings;el('cancelArmSettings').onclick=closeSettings;
dialog.addEventListener('cancel',e=>{e.preventDefault();closeSettings()});
el('saveArmSettings').onclick=async()=>{
    if(busy||!draft)return;lock(true);status('Сохранение…');
    try{
        const saved=await api('/api/settings','PUT',{...draft,one_c:oneCPayload()});
        settingsRevision++;
        window.applyArmScaleSettings({scales:saved.scales.map(({id,name,color,source})=>({id,name,color,source})),default_scales:saved.default_scales});
        window.configureMaterialsRefresh?.(saved.one_c.materials_refresh_interval_seconds);
        window.applyArmMinimumStock?.(saved.one_c.min_stock_kg);
        lock(false);closeSettings();
    }catch(e){status(e.message,true)}finally{lock(false)}
};
const fullscreen=el('fullscreenBtn');
function renderFullscreen(){
    const active=!!document.fullscreenElement;fullscreen.setAttribute('aria-pressed',String(active));
    fullscreen.title=active?'Выйти из полноэкранного режима':'На весь экран';fullscreen.setAttribute('aria-label',fullscreen.title);
    fullscreen.querySelector('path').setAttribute('d',active?'M3 8h5V3m13 5h-5V3M8 21v-5H3m13 5v-5h5':'M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5');
}
fullscreen.onclick=async()=>{
    try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen()}
    catch(_){fullscreen.title='Браузер не разрешил полноэкранный режим';fullscreen.setAttribute('aria-label',fullscreen.title);el('message-in').textContent=fullscreen.title}
};
document.addEventListener('fullscreenchange',renderFullscreen);
if(!document.fullscreenEnabled||!document.documentElement.requestFullscreen){
    fullscreen.disabled=true;fullscreen.title='Полноэкранный режим недоступен в этом браузере';fullscreen.setAttribute('aria-label',fullscreen.title);
}else renderFullscreen();
const initialRevision=settingsRevision;
api('/api/workstation/scales').then(data=>{if(settingsRevision===initialRevision)window.applyArmScaleSettings(data)}).catch(()=>{if(settingsRevision===initialRevision)window.armSettingsUnavailable()});
})();