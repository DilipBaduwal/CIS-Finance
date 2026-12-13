// Charts and the floating window that holds them, shared by the overview and initiatives pages.
window.Charts = (() => {
  const make = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };
  const plural = (count, one, many) => `${count} ${count === 1 ? one : many}`;
  const share = (part, whole) => whole ? Math.round(100 * part / whole) : 0;

  const tooltip = make('div', 'chart-tip hidden');
  tooltip.setAttribute('role', 'tooltip');
  document.body.append(tooltip);
  const hideTip = () => tooltip.classList.add('hidden');
  const showTip = (row, x, y) => {
    tooltip.replaceChildren(make('b', '', row.label), ...row.details.map(text => make('span', '', text)));
    tooltip.classList.remove('hidden');
    tooltip.style.left = `${Math.min(x + 14, window.innerWidth - tooltip.offsetWidth - 8)}px`;
    tooltip.style.top = `${Math.min(y + 14, window.innerHeight - tooltip.offsetHeight - 8)}px`;
  };

  // A row is { label, value, details, open }: hover shows the details, click opens it.
  function hoverable(element, row) {
    element.type = 'button';
    element.setAttribute('aria-label', [row.label, ...row.details].join(', '));
    element.addEventListener('pointermove', event => showTip(row, event.clientX, event.clientY));
    element.addEventListener('pointerleave', hideTip);
    element.addEventListener('focus', () => {
      if (!element.matches(':focus-visible')) return;
      const box = element.getBoundingClientRect();
      showTip(row, box.left, box.bottom);
    });
    element.addEventListener('blur', hideTip);
    element.addEventListener('click', () => {
      hideTip();
      row.open?.();
    });
  }

  // One series per chart, so a single colour and no legend; every bar carries its value.
  function barChart(note, rows) {
    const section = make('section', 'chart');
    section.append(make('p', 'chart-note', note));
    const most = Math.max(1, ...rows.map(row => row.value));
    rows.forEach(row => {
      const line = make('button', 'bar-row');
      const track = make('span', 'bar-track');
      const bar = make('i');
      bar.style.width = `${100 * row.value / most}%`;
      track.append(bar);
      line.append(make('span', 'bar-label', row.label), track, make('b', '', row.value));
      hoverable(line, row);
      section.append(line);
    });
    return section;
  }

  // Part of a whole: a donut with a legend that names every slice and gives its value.
  function donutChart(note, rows, total, caption = 'initiatives') {
    const SVG = 'http://www.w3.org/2000/svg';
    const section = make('section', 'chart');
    const svg = document.createElementNS(SVG, 'svg');
    svg.setAttribute('viewBox', '0 0 120 120');
    svg.setAttribute('class', 'donut');
    svg.setAttribute('aria-hidden', 'true');
    let start = 0;
    const legend = make('div', 'legend');
    rows.forEach(row => {
      const part = total ? 100 * row.value / total : 0;
      const gap = rows.length > 1 ? 0.7 : 0;
      const slice = document.createElementNS(SVG, 'circle');
      Object.entries({
        cx: 60, cy: 60, r: 46, pathLength: 100, fill: 'none', 'stroke-width': 22,
        'stroke-dasharray': `${Math.max(part - gap, 0.4)} 100`, 'stroke-dashoffset': -start,
        transform: 'rotate(-90 60 60)'
      }).forEach(([key, value]) => slice.setAttribute(key, value));
      slice.style.stroke = row.colour;
      slice.addEventListener('pointermove', event => showTip(row, event.clientX, event.clientY));
      slice.addEventListener('pointerleave', hideTip);
      slice.addEventListener('click', () => {
        hideTip();
        row.open?.();
      });
      svg.append(slice);
      start += part;

      const key = make('button', 'legend-row');
      const swatch = make('i');
      swatch.style.background = row.colour;
      key.append(swatch, make('span', '', row.label), make('b', '', row.value), make('small', '', `${share(row.value, total)}%`));
      hoverable(key, row);
      legend.append(key);
    });
    [['donut-total', 58, total], ['donut-caption', 72, caption]].forEach(([name, y, text]) => {
      const label = document.createElementNS(SVG, 'text');
      label.setAttribute('x', 60);
      label.setAttribute('y', y);
      label.setAttribute('class', name);
      label.textContent = text;
      svg.append(label);
    });
    const layout = make('div', 'donut-layout');
    layout.append(svg, legend);
    section.append(make('p', 'chart-note', note), layout);
    return section;
  }

  // An ordered spread: columns from lowest to highest.
  function columnChart(note, rows, axis) {
    const section = make('section', 'chart');
    const columns = make('div', 'columns');
    const most = Math.max(1, ...rows.map(row => row.value));
    rows.forEach(row => {
      const column = make('button', 'column');
      const plot = make('span', 'column-plot');
      const bar = make('i');
      bar.style.height = `${100 * row.value / most}%`;
      plot.append(make('b', '', row.value), bar);
      column.append(plot, make('span', 'column-label', row.short));
      hoverable(column, row);
      columns.append(column);
    });
    section.append(make('p', 'chart-note', note), columns, make('p', 'axis-note', axis));
    return section;
  }

  // A name keeps its colour while filters and searches change the donut.
  const colours = new Map();
  function colourFor(name, inUse) {
    let slot = colours.get(name);
    if (!slot || inUse.has(slot)) {
      slot = [1, 2, 3, 4, 5].find(number => !inUse.has(number));
      if (!colours.has(name)) colours.set(name, slot);
    }
    inUse.add(slot);
    return `var(--series-${slot})`;
  }

  // A window that floats under the button that opened it. It can be dragged by its title bar.
  function floatingWindow(modal, opener) {
    const bar = modal.querySelector('.insights-bar');
    const closer = bar.querySelector('button');
    const isOpen = () => !modal.classList.contains('hidden');
    const close = (focus = true) => {
      hideTip();
      modal.classList.add('hidden');
      if (focus) opener()?.focus({ preventScroll: true });
    };
    // Scroll up first if there is little room below the button.
    function place() {
      const anchor = opener();
      if (window.innerHeight - anchor.getBoundingClientRect().bottom < 640) {
        window.scrollBy({ top: anchor.getBoundingClientRect().top - 110, behavior: 'instant' });
      }
      const box = anchor.getBoundingClientRect();
      const left = box.left + box.width / 2 - modal.offsetWidth / 2;
      modal.style.left = `${Math.max(12, Math.min(left, window.innerWidth - modal.offsetWidth - 12)) + window.scrollX}px`;
      modal.style.top = `${box.bottom + window.scrollY + 8}px`;
      modal.style.maxHeight = `${Math.max(380, window.innerHeight - box.bottom - 20)}px`;
    }
    function open(draw) {
      // The AI Advisor popup would cover the window.
      document.querySelector('.adv-pop:not([hidden]) .adv-x')?.click();
      modal.classList.remove('hidden');
      modal.style.height = '';
      modal.scrollTop = 0;
      draw();
      place();
      closer.focus({ preventScroll: true });
    }
    // For a window opened by hovering: never move the page, and keep the whole window on screen.
    // It goes below the button, else above it, else beside it.
    function placeWithoutScrolling() {
      const box = opener().getBoundingClientRect();
      const header = 84;
      const gap = 10;
      modal.style.height = '';
      modal.style.maxHeight = 'none';
      const room = window.innerHeight - header - 12;
      // Tall enough for the content, and for a list of companies after a click.
      const height = Math.min(room, Math.max(modal.offsetHeight, 400));
      const width = modal.offsetWidth;
      const clamp = (value, least, most) => Math.max(least, Math.min(value, most));
      let left = clamp(box.left + box.width / 2 - width / 2, 12, window.innerWidth - width - 12);
      let top;
      if (window.innerHeight - box.bottom - gap - 8 >= height) {
        top = box.bottom + gap;
      } else if (box.top - gap - header >= height) {
        top = box.top - gap - height;
      } else {
        top = clamp(box.top + box.height / 2 - height / 2, header, window.innerHeight - height - 12);
        if (box.right + gap + width <= window.innerWidth - 12) left = box.right + gap;
        else if (box.left - gap - width >= 12) left = box.left - gap - width;
      }
      modal.style.left = `${left + window.scrollX}px`;
      modal.style.top = `${top + window.scrollY}px`;
      modal.style.height = modal.style.maxHeight = `${height}px`;
    }
    function openOnHover(draw) {
      modal.classList.remove('hidden');
      modal.scrollTop = 0;
      draw();
      placeWithoutScrolling();
    }
    closer.addEventListener('click', () => close());
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && isOpen()) close();
    });

    let grip = null;
    bar.addEventListener('pointerdown', event => {
      if (event.target.closest('button')) return;
      const box = modal.getBoundingClientRect();
      grip = { x: event.clientX - box.left, y: event.clientY - box.top };
      bar.setPointerCapture(event.pointerId);
    });
    bar.addEventListener('pointermove', event => {
      if (!grip) return;
      const clamp = (value, most) => Math.min(Math.max(value, 0), Math.max(most, 0));
      modal.style.left = `${clamp(event.clientX - grip.x, window.innerWidth - modal.offsetWidth) + window.scrollX}px`;
      modal.style.top = `${clamp(event.clientY - grip.y, window.innerHeight - bar.offsetHeight) + window.scrollY}px`;
    });
    ['pointerup', 'pointercancel'].forEach(type => bar.addEventListener(type, () => { grip = null; }));
    return { isOpen, open, openOnHover, close };
  }

  // Hovering a trigger opens the window and leaving closes it. A click keeps it open until ×, Esc or
  // a click anywhere outside it. keyOf names what a trigger shows.
  function hoverTriggers({ panel, modal, selector, keyOf, current, show }) {
    let pinned = false;
    let openTimer;
    let closeTimer;
    const triggerAt = element => element.closest?.(selector);
    const keep = () => clearTimeout(closeTimer);
    const closeSoon = () => {
      keep();
      if (!pinned) closeTimer = setTimeout(() => panel.close(false), 300);
    };

    document.addEventListener('pointerover', event => {
      const over = triggerAt(event.target);
      if (event.pointerType !== 'mouse' || !over || over.contains(event.relatedTarget)) return;
      keep();
      if (panel.isOpen() && (pinned || keyOf(over) === current())) return;
      clearTimeout(openTimer);
      openTimer = setTimeout(() => {
        pinned = false;
        show(keyOf(over));
      }, 150);
    });
    document.addEventListener('pointerout', event => {
      const left = triggerAt(event.target);
      if (event.pointerType !== 'mouse' || !left || left.contains(event.relatedTarget)) return;
      clearTimeout(openTimer);
      closeSoon();
    });
    modal.addEventListener('pointerenter', keep);
    modal.addEventListener('pointerleave', event => {
      if (event.pointerType === 'mouse') closeSoon();
    });
    modal.addEventListener('pointerdown', () => { pinned = true; keep(); });

    function pin(key) {
      clearTimeout(openTimer);
      keep();
      if (!panel.isOpen() || key !== current()) show(key);
      pinned = true;
    }
    document.addEventListener('click', event => {
      const clicked = triggerAt(event.target);
      if (clicked) {
        // A second click on a button that is already holding the window open closes it.
        if (clicked.matches('button') && pinned && panel.isOpen() && keyOf(clicked) === current()) panel.close(false);
        else pin(keyOf(clicked));
        return;
      }
      // The path is taken before a chart redraws, so clicks on replaced bars still count as inside.
      if (panel.isOpen() && !event.composedPath().includes(modal)) panel.close(false);
    });
    document.addEventListener('keydown', event => {
      const focused = triggerAt(event.target);
      if (!focused || focused.matches('button') || !['Enter', ' '].includes(event.key)) return;
      event.preventDefault();
      pin(keyOf(focused));
      modal.querySelector('.insights-bar button').focus({ preventScroll: true });
    });
  }

  return { make, plural, share, hideTip, hoverable, hoverTriggers, barChart, donutChart, columnChart, colourFor, floatingWindow };
})();
