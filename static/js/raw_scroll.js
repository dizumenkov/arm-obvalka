(() => {
'use strict';
// Scroll table contents by approximately one viewport for a touch-friendly
// alternative to dragging the scrollbar's thumb.
for (const button of document.querySelectorAll('[data-scroll-target]')) {
    const target = document.getElementById(button.dataset.scrollTarget);
    if (!target) continue;
    button.addEventListener('click', () => {
        const direction = Number(button.dataset.scrollDirection);
        if (direction !== -1 && direction !== 1) return;
        const step = Math.max(80, Math.round(target.clientHeight * 0.8));
        target.scrollBy({top: direction * step, behavior: 'smooth'});
    });
}
})();
