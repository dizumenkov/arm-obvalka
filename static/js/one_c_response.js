/* Display non-JSON 1C replies without executing remote scripts in ARM's origin. */
(() => {
    'use strict';
    window.showOneCResponse = payload => {
        const response = payload?.response;
        if (!response || !['text','html','xml'].includes(response.kind) ||
            typeof response.body !== 'string') return;
        let dialog = document.getElementById('oneCResponseDialog');
        if (dialog) { if (dialog.open) dialog.close(); dialog.remove(); }
        dialog = document.createElement('dialog');
        dialog.id = 'oneCResponseDialog';
        dialog.setAttribute('aria-label', 'Ответ сервера 1С');
        Object.assign(dialog.style, {width:'min(1100px,95vw)', maxHeight:'94dvh',
            padding:'16px', overflow:'auto'});
        const header = document.createElement('header');
        Object.assign(header.style, {display:'flex',alignItems:'center',gap:'12px',
            justifyContent:'space-between',marginBottom:'12px'});
        const title = document.createElement('h2');
        title.textContent = `Ответ 1С · HTTP ${response.http_status}`;
        const close = document.createElement('button');
        close.type = 'button'; close.textContent = 'Закрыть';
        Object.assign(close.style, {minHeight:'48px',minWidth:'100px'});
        close.onclick = () => dialog.close();
        header.append(title,close); dialog.append(header);
        const note = document.createElement('p');
        note.textContent = response.content_type + ' · Request_ID: ' + response.request_id;
        dialog.append(note);
        if (response.kind === 'html') {
            const frame = document.createElement('iframe');
            frame.title = 'HTML-ответ 1С';
            // Empty sandbox deliberately excludes scripts, same-origin, forms,
            // popups and top-level navigation. No credentials reach the frame.
            frame.setAttribute('sandbox','');
            frame.referrerPolicy = 'no-referrer';
            const policy = "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; " +
                           "img-src data:; font-src data:; base-uri 'none'; form-action 'none'";
            frame.setAttribute('csp',policy);
            frame.srcdoc = '<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" ' +
                           'content="' + policy + '">' + response.body;
            Object.assign(frame.style,{width:'100%',height:'68dvh',border:'1px solid #ccc'});
            dialog.append(frame);
        } else {
            const content = document.createElement('pre');
            content.textContent = response.body; // Never innerHTML, even for XML.
            Object.assign(content.style,{whiteSpace:'pre-wrap',overflowWrap:'anywhere',
                maxHeight:'68dvh',overflow:'auto',userSelect:'text'});
            dialog.append(content);
        }
        dialog.addEventListener('close',()=>dialog.remove(),{once:true});
        document.body.append(dialog); dialog.showModal();
    };
})();
