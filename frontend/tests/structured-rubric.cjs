const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { verifierBuild, verifierBuildServi } = require('./build-verifie.cjs');

const target = new URL(process.env.ATELIER_RECETTE_URL);
assert.equal(target.hostname, '127.0.0.1');
assert.ok(Number(target.port) >= 8800, 'Utilisez un port isolé de l’instance de travail.');

const documents = [
  { id: 36, kind: 'subject', name: 'Sujet et corrigé fictifs.pdf', pages: 3, page_ids: [122, 123, 124] },
  { id: 81, kind: 'rubric_json', name: 'bareme-fictif.json', digest: 'b'.repeat(64), pages: 0, page_ids: [] },
];
const preview = {
  source_id: 81, digest: documents[1].digest, name: documents[1].name,
  title: 'Évaluation fictive de version', declared_version: '1.4', format_version: '1',
  source: 'Corrigé à fournir.pdf', unit: '0.25', max_units: 6, total_points: '1.5',
  exercises: [{ id: '2', max_units: 6 }],
  questions: [{ id: '2.3a', exercise: '2', max_units: 1 }, { id: '2.3b', exercise: '2', max_units: 5 }],
  criteria: [
    { id: '2.3a.1', question: '2.3a', label: 'Lecture du signe', step: '0.25', max: '0.25', values: ['0', '0.25'] },
    { id: '2.3b.1', question: '2.3b', label: 'Conclusion justifiée', step: '0.25', max: '1.25', values: ['0', '0.25', '1.25'], rules: 'Deux justifications ouvrent le maximum.' },
  ],
  data: { f: 'Texte source ' }, rules: ['Ne pas cumuler les deux voies.'],
  warnings: ['$.extension · champ conservé dans l’original'], source_matches: [],
};
const referenceStatus = { version: 1, variant: 'B', rounding: '0.25', mode: 'global', rubric: true,
  maximum: '2', bonus: '0', declared_maximum: '2', warnings: [], questions: [
    { question: '2.3a', criteria: ['2.3a.1'], maximum: '1.5', bonus: '0', dependencies: [], missing: [] },
    { question: '2.3b', criteria: ['2.3b.1'], maximum: '0.5', bonus: '0', dependencies: [], missing: [] },
  ] };

(async () => {
  verifierBuild();
  await verifierBuildServi(target.origin);
  const browser = await chromium.launch({ headless: process.env.ATELIER_RECETTE_HEADLESS === '1',
    executablePath: process.env.ATELIER_RECETTE_BROWSER || '/usr/bin/google-chrome',
    args: ['--disable-background-networking', '--disable-component-update'] });
  try {
    const context = await browser.newContext({ viewport: { width: 1360, height: 900 } });
    const requests = [];
    let bonus = referenceStatus.bonus;
    let assessment = { id: 7, title: 'Évaluation de recette fictive', profile: 'Terminale EDS maths', group_id: 5,
      date: '2026-11-23', variant: 'B', version: 1, rubric: [], rounding: '0.25' };
    await context.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== target.origin) return route.abort();
      if (!url.pathname.startsWith('/api/v1/')) return route.continue();
      const path = url.pathname.slice('/api/v1'.length);
      const method = request.method();
      requests.push({ method, path, body: request.postData() });
      let json;
      if (path === '/state') json = { workspaces: [{ id: 1, name: 'Espace fictif' }], groups: [{ id: 5, year: '2026-2027', name: 'Groupe fictif' }], students: [], assessments: [assessment], jobs: [] };
      else if (path === '/assessments/7') json = { assessment, documents, copies: [], roster: [], pages: [], reference_status: { ...referenceStatus, bonus } };
      else if (path === '/curriculum') json = [];
      else if (path === '/assessments/7/structured-rubrics' || path === '/assessments/7/structured-rubrics/81') json = preview;
      else if (path === '/assessments/7/rubric/impact' && method === 'POST') json = { criteria: ['2.3a.1', '2.3b.1'], copies: [], coherence: [],
        changes: [{ criterion_id: '2.3b.1', fields: [{ field: 'rules', before: 'Ancienne règle fictive', after: 'Deux justifications ouvrent le maximum.' }] }],
        copy_impacts: [{ id: 521, version: 5, snapshot_id: 601, proposals: ['2.3b.1'], decisions: ['2.3b.1'], annotations: ['a5'], feedback: true }],
        jobs: [{ id: 44, kind: 'grade', state: 'queued' }],
        activation_token: 'a'.repeat(64), document_findings: [{ code: 'document_total', question: '2.3b', message: 'Deux totaux différents.', source: 'Corrigé', localization: 'page 2', blocking: true }] };
      else if (path === '/assessments/7/rubric' && method === 'PUT') {
        const input = request.postDataJSON();
        const { activation_token, ...structured } = input.structured_rubric;
        assert.equal(activation_token, 'a'.repeat(64));
        assessment = { ...assessment, ...input, version: 2,
          structured_rubric: { ...structured, name: preview.name, declared_version: preview.declared_version,
            format_version: preview.format_version, confirmed_at: '2026-11-23T08:00:00Z' } };
        json = assessment;
      } else json = [];
      return route.fulfill({ json });
    });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(new URL('/#/evaluations/7/documents', target).href);
    await page.getByRole('heading', { name: 'Évaluation de recette fictive' }).waitFor();
    await page.getByLabel('Fichier de barème JSON structuré').setInputFiles({
      name: preview.name, mimeType: 'application/json', buffer: Buffer.from('{"barème":"fictif"}'),
    }, { timeout: 4500 });
    await page.getByText('Corrigé à fournir.pdf', { exact: false }).waitFor();
    const points = [page.getByText(/^Barème de 2/), page.getByText(/^Total annoncé contrôlé/),
      page.getByRole('cell', { name: /^1,5 points?$/ }), page.getByText(/^2 questions · 2 critères · 6 unités/),
    ];
    assert.deepEqual(await Promise.all(points.map(async element => (await element.innerText()).replace(/\s+/g, ' ').trim())), [
      'Barème de 2 points hors bonus · arrondi sur 20 au pas de 0,25',
      'Total annoncé contrôlé · 2 points hors bonus',
      '1,5 point',
      '2 questions · 2 critères · 6 unités · 1,5 point',
    ]);
    assert.equal(await page.getByLabel('Identifiant', { exact: true }).count(), 0);
    await page.getByRole('button', { name: 'Préparer cette version' }).click();
    assert.deepEqual(await page.getByLabel('Identifiant', { exact: true }).evaluateAll(nodes => nodes.map(node => node.value)), ['2.3a.1', '2.3b.1']);
    await page.getByText('Références par question', { exact: true }).click();
    await page.getByLabel('Question à documenter').selectOption('2.3a');
    await page.getByRole('button', { name: 'Structurer 2.3a' }).click();
    assert.equal(await page.getByLabel('Corrigé de la question').inputValue(), '', 'Les attendus ne remplacent pas le corrigé.');
    await page.getByText('Attendus du JSON à rapprocher', { exact: true }).waitFor();
    await page.getByLabel('Énoncé de la question').fill('Donner le signe du terme étudié.');
    await page.getByLabel('Corrigé de la question').fill('Relever le signe négatif justifié sur l’intervalle.');
    await page.getByLabel('Fichier pour le rôle Sujet', { exact: true }).selectOption('36');
    await page.getByLabel('Fichier pour le rôle Corrigé', { exact: true }).selectOption('36');
    await page.getByLabel('Corrigé · page 2', { exact: true }).check();
    await page.getByLabel('Section pour Corrigé', { exact: true }).fill('Correction seconde partie');
    const check = page.getByRole('button', { name: 'Contrôler la cohérence' });
    await check.click();
    await page.getByText(/Deux totaux différents/).waitFor();
    await page.getByText('Ancienne règle fictive', { exact: true }).waitFor({ timeout: 4000 });
    await page.getByText('Copies et instantanés concernés', { exact: true }).click({ timeout: 4000 });
    await page.getByText('Copie locale 521 · v5', { exact: true }).waitFor({ timeout: 4000 });
    await page.getByText('Tâches à réexaminer', { exact: true }).click({ timeout: 4000 });
    await page.getByText('44 · Correction · En file', { exact: true }).waitFor({ timeout: 4000 });
    const arbitration = page.getByLabel('Arbitrage pour 2.3b');
    await arbitration.selectOption('confirmed');
    await page.getByLabel('Motif pour 2.3b').fill('Retenu sur le document, page 2.');
    await page.getByLabel('Document retenu pour 2.3b').selectOption('36');
    await page.getByLabel('Je confirme avoir relu le barème, les règles et les références retenues').check();
    await check.click();
    await page.getByRole('button', { name: 'Confirmer la nouvelle version' }).click();
    await page.getByText('Références et barème enregistrés.', { exact: true }).waitFor();
    const write = requests.filter(request => request.method === 'PUT');
    assert.equal(write.length, 1);
    const sent = JSON.parse(write[0].body);
    assert.equal(sent.expected_maximum, '1.5');
    assert.deepEqual(sent.rubric[1].values, ['0', '0.25', '1.25']);
    assert.deepEqual(sent.structured_rubric.document_roles, [
      { file_id: 36, role: 'subject', pages: [], section: '' },
      { file_id: 36, role: 'reference', pages: [123], section: 'Correction seconde partie' },
    ]);
    assert.deepEqual(sent.structured_rubric.arbitrations['2.3b'], {
      resolution: 'confirmed', reason: 'Retenu sur le document, page 2.', file_id: 36,
    });
    assert.equal(sent.structured_rubric.confirmed, true);
    bonus = '0.75';
    await page.reload();
    await page.getByText('Barème de 2 points hors bonus · bonus au plus 0,75 point · arrondi sur 20 au pas de 0,25', { exact: true }).waitFor();
    assert.equal(requests.some(request => /\/(jobs|providers)\b/.test(request.path)), false);
    assert.deepEqual(errors, []);
    console.log('Chrome avec réponses locales simulées · bonus nul masqué, bonus de 0,75 point affiché, accords, import et activation du barème.');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
