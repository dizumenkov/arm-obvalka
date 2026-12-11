(() => {
'use strict';

// Each raw-material list has a single vertical touch rail:
// [up button] [draggable track + thumb] [down button].
// Native table scrolling by wheel, finger or keyboard continues to work.
for (const track of document.querySelectorAll('[data-scroll-track]')) {
    const scroller = document.getElementById(track.dataset.scrollTrack);
    const thumb = track.querySelector('.raw-scroll-thumb');
    if (!scroller || !thumb) continue;
    const buttons = [...track.parentElement.querySelectorAll('[data-scroll-target]')];
    let pointerId = null, grabOffset = 0;

    function metrics() {
        const max = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
        const height = Math.max(0, track.clientHeight);
        const thumbHeight = max === 0 ? height : Math.min(height,
            Math.max(28, Math.round(height * scroller.clientHeight / scroller.scrollHeight)));
        return {max, height, thumbHeight, travel: Math.max(0, height - thumbHeight)};
    }
    function update() {
        const m = metrics(), ratio = m.max ? Math.min(1, Math.max(0, scroller.scrollTop / m.max)) : 0;
        thumb.style.height = m.thumbHeight + 'px';
        thumb.style.top = (m.travel * ratio) + 'px';
        track.classList.toggle('is-disabled', m.max === 0);
        track.setAttribute('aria-disabled', String(m.max === 0));
        track.setAttribute('aria-valuenow', String(Math.round(ratio * 100)));
        for (const button of buttons) {
            const direction = Number(button.dataset.scrollDirection);
            button.disabled = direction < 0 ? scroller.scrollTop <= 0 : scroller.scrollTop >= m.max - 1;
        }
    }
    function setFromPointer(clientY) {
        const m = metrics();
        if (!m.max || !m.travel) return;
        const y = clientY - track.getBoundingClientRect().top - grabOffset;
        const ratio = Math.min(1, Math.max(0, y / m.travel));
        scroller.scrollTop = ratio * m.max;
        update();
    }
    track.addEventListener('pointerdown', event => {
        if (event.pointerType === 'mouse' && event.button !== 0) return;
        const m = metrics();
        if (m.max === 0) return;
        event.preventDefault();
        const y = event.clientY - track.getBoundingClientRect().top;
        const thumbTop = m.travel * Math.min(1, Math.max(0, scroller.scrollTop / m.max));
        grabOffset = event.target === thumb ? y - thumbTop : m.thumbHeight / 2;
        pointerId = event.pointerId;
        track.setPointerCapture?.(pointerId);
        setFromPointer(event.clientY);
    });
    track.addEventListener('pointermove', event => {
        if (event.pointerId === pointerId) setFromPointer(event.clientY);
    });
    function stopDrag(event) {
        if (event.pointerId !== pointerId) return;
        if (track.hasPointerCapture?.(pointerId)) track.releasePointerCapture(pointerId);
        pointerId = null;
    }
    track.addEventListener('pointerup', stopDrag);
    track.addEventListener('pointercancel', stopDrag);
    track.addEventListener('keydown', event => {
        const key = event.key, height = Math.max(80, Math.round(scroller.clientHeight * 0.8));
        const step = Math.max(36, Math.round(scroller.clientHeight * 0.2));
        let offset = 0;
        if (key === 'ArrowUp') offset = -step;
        else if (key === 'ArrowDown') offset = step;
        else if (key === 'PageUp') offset = -height;
        else if (key === 'PageDown') offset = height;
        else if (key === 'Home') scroller.scrollTop = 0;
        else if (key === 'End') scroller.scrollTop = metrics().max;
        else return;
        event.preventDefault();
        if (offset) scroller.scrollBy({top: offset, behavior: 'instant'});
        update();
    });
    for (const button of buttons) {
        button.addEventListener('click', () => {
            const direction = Number(button.dataset.scrollDirection);
            if (direction !== -1 && direction !== 1) return;
            const step = Math.max(80, Math.round(scroller.clientHeight * 0.8));
            scroller.scrollBy({top: direction * step, behavior: 'smooth'});
        });
    }
    scroller.addEventListener('scroll', update, {passive:true});
    if (typeof ResizeObserver !== 'undefined') {
        const resize = new ResizeObserver(update);
        resize.observe(scroller);
        resize.observe(track);
        if (scroller.firstElementChild) resize.observe(scroller.firstElementChild);
    }
    if (typeof MutationObserver !== 'undefined') {
        const changes = new MutationObserver(update);
        changes.observe(scroller, {childList:true, subtree:true});
    }
    window.addEventListener('resize', update);
    update();
}
})();
