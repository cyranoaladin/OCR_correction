'use strict';

const formulairesEnCours = new WeakSet();

document.addEventListener('submit', (event) => {
  const formulaire = event.target;
  if (!formulaire.matches('form[method="post" i]') || event.defaultPrevented) {
    return;
  }
  if (formulairesEnCours.has(formulaire)) {
    event.preventDefault();
    return;
  }
  formulairesEnCours.add(formulaire);
  // Le navigateur a déjà inclus le nom et la valeur du bouton dans les données de l’envoi.
  formulaire.addEventListener('formdata', () => {
    for (const bouton of formulaire.querySelectorAll('button[type="submit"], button:not([type]), input[type="submit"]')) {
      if (!bouton.disabled) {
        bouton.disabled = true;
        bouton.dataset.envoiCircuit = '';
      }
    }
  }, { once: true });
});

window.addEventListener('pageshow', () => {
  for (const bouton of document.querySelectorAll('[data-envoi-circuit]')) {
    bouton.disabled = false;
    delete bouton.dataset.envoiCircuit;
    formulairesEnCours.delete(bouton.form);
  }
});

function centerScanMarker(scrollRegion, marker) {
  const viewport = scrollRegion.getBoundingClientRect();
  scrollRegion.scrollTop += marker.getBoundingClientRect().top - viewport.top - viewport.height / 2;
}

for (const viewer of document.querySelectorAll('[data-visionneuse]')) {
  const toolbar = viewer.querySelector('[data-viewer-controls]');
  const pageSelect = viewer.querySelector('[data-page-select]');
  const zoomSelect = viewer.querySelector('[data-zoom-select]');
  const scans = viewer.querySelectorAll('[data-scan-page]');
  const scrollRegion = viewer.querySelector('.scan-scroll');
  const status = viewer.querySelector('[data-scan-status]');

  const showPage = () => {
    for (const scan of scans) {
      scan.hidden = scan.dataset.scanPage !== pageSelect.value;
      scan.querySelector('[data-repere-scan]').hidden = true;
    }
    scrollRegion.scrollTo(0, 0);
    status.textContent = `Page ${pageSelect.selectedOptions[0].textContent.trim()} affichée.`;
  };

  pageSelect.addEventListener('change', showPage);
  zoomSelect.addEventListener('change', () => {
    viewer.dataset.zoom = zoomSelect.value;
    const marker = viewer.querySelector('[data-repere-scan]:not([hidden])');
    if (marker) {
      centerScanMarker(scrollRegion, marker);
    }
  });
  const aideClavier = viewer.querySelector('[data-raccourcis-scan]');
  scrollRegion.setAttribute('aria-describedby', aideClavier.id);
  scrollRegion.addEventListener('keydown', (event) => {
    if (event.target !== scrollRegion || event.altKey || event.ctrlKey || event.metaKey) {
      return;
    }
    const changePage = event.key === 'PageUp' || event.key === 'PageDown';
    const changeZoom = event.key === '+' || event.key === '-' || event.key === '−';
    if (!changePage && !changeZoom) {
      return;
    }
    const selecteur = changePage ? pageSelect : zoomSelect;
    const direction = event.key === 'PageDown' || event.key === '+' ? 1 : -1;
    const index = selecteur.selectedIndex + direction;
    event.preventDefault();
    if (index >= 0 && index < selecteur.options.length) {
      selecteur.selectedIndex = index;
      selecteur.dispatchEvent(new Event('change', { bubbles: true }));
    }
  });
  const fragment = document.getElementById(window.location.hash.slice(1));
  if (fragment?.matches('[data-scan-page]') && viewer.contains(fragment)) {
    pageSelect.value = fragment.dataset.scanPage;
  }
  showPage();
  toolbar.hidden = false;
}

document.addEventListener('click', (event) => {
  const link = event.target.closest('[data-ouvrir-scan]');
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
    return;
  }
  const scan = document.getElementById(link.hash.slice(1));
  const viewer = scan?.closest('[data-visionneuse]');
  if (!viewer || !scan.matches('[data-scan-page]')) {
    return;
  }
  event.preventDefault();
  const pageSelect = viewer.querySelector('[data-page-select]');
  pageSelect.value = scan.dataset.scanPage;
  pageSelect.dispatchEvent(new Event('change', { bubbles: true }));
  const limits = viewer.getBoundingClientRect();
  if (limits.top < 0 || limits.top >= window.innerHeight) {
    viewer.scrollIntoView({ block: 'start' });
  }

  const y = Number(link.dataset.yPct);
  if (link.hasAttribute('data-y-pct') && Number.isFinite(y) && y >= 0 && y <= 100) {
    const marker = scan.querySelector('[data-repere-scan]');
    const position = `${y}%`;
    marker.style.top = position;
    marker.hidden = false;
    viewer.querySelector('[data-scan-status]').textContent += ' Repère vertical affiché.';
    scan.querySelector('img').decode().then(() => {
      if (!scan.hidden && !marker.hidden && marker.style.top === position) {
        centerScanMarker(viewer.querySelector('.scan-scroll'), marker);
      }
    }).catch(() => {});
  }
});

const questionRows = document.querySelectorAll('[data-question-circuit]');
let activeQuestion = '';

function marquerQuestion(question, element) {
  if (!question || question === activeQuestion) {
    return;
  }
  activeQuestion = question;
  for (const row of questionRows) {
    row.classList.toggle('question-active', row.dataset.questionCircuit === question);
  }
  if (element) {
    element.dispatchEvent(new CustomEvent('circuit:question', { detail: { question }, bubbles: true }));
  }
}

document.addEventListener('focusin', (event) => {
  const row = event.target.closest('[data-question-circuit]');
  if (row) {
    marquerQuestion(row.dataset.questionCircuit, row);
  }
});

document.addEventListener('click', (event) => {
  const link = event.target.closest('[data-lien-bareme]');
  if (link) {
    const question = link.dataset.lienBareme;
    const bareme = document.getElementById(`bareme-${question}`);
    if (bareme) {
      bareme.open = true;
      marquerQuestion(question, link);
    }
  }
});

document.addEventListener('circuit:restaurer-question', (event) => {
  marquerQuestion(event.detail.question);
});
