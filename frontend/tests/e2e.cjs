const assert = require('node:assert/strict');
const fs = require('node:fs');
const { execFileSync } = require('node:child_process');
const Papa = require('papaparse');
const { chromium } = require('playwright');
const { resolve } = require('node:path');
const TARGET_URL = process.env.ATELIER_RECETTE_URL || 'http://127.0.0.1:8765';
const PROOF = resolve(process.env.ATELIER_RECETTE_PROOFS || '/tmp/atelier-frontend-proof');
fs.mkdirSync(PROOF, { recursive: true });

(async () => {
  const browser = await chromium.launch({
    headless: process.env.ATELIER_RECETTE_HEADLESS === '1',
    ...(process.env.ATELIER_RECETTE_BROWSER ? { executablePath: process.env.ATELIER_RECETTE_BROWSER } : {}),
  });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
  await context.route('**/*', route => new URL(route.request().url()).origin === new URL(TARGET_URL).origin
    ? route.continue() : route.abort());
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', msg => { if (msg.type() === 'error' && !msg.text().includes('Failed to load resource')) errors.push(msg.text()); });
  try {
    await page.goto(TARGET_URL);
    await page.getByRole('heading', { name: 'Tableau de bord' }).waitFor();
    const health = await (await page.request.get(TARGET_URL + '/api/v1/health')).json();
    assert.equal(health.worker, true, 'La recette attend un worker actif sur la base de test.');
    assert.ok(health.migration >= 2, 'La recette attend au moins la migration 002.');
    await page.screenshot({ path: PROOF + '/tableau-de-bord.png', fullPage: true });
    await page.getByRole('link', { name: 'Classes', exact: true }).click();
    await page.getByLabel('Contenu CSV').fill('student_id;nom;prenom;classe\n001;D’Étude fictive;Élie;Classe de recette\n002;D’Étude fictive;Élie;Classe de recette');
    await page.getByLabel('Les identifiants appartiennent au même domaine').check();
    await page.getByRole('button', { name: 'Afficher l’aperçu' }).click();
    await page.getByRole('cell', { name: '001', exact: true }).waitFor();
    await page.getByRole('cell', { name: '002', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Valider l’import' }).click();
    await page.getByText('Élèves enregistrés.', { exact: true }).waitFor();
    await page.getByRole('link', { name: 'Paramètres' }).click();
    const readDefault = page.getByLabel('Modèle de lecture · OpenAI API', { exact: true });
    const verifyDefault = page.getByLabel('Modèle de vérification · OpenAI API', { exact: true });
    for (const [field, model] of [[readDefault, 'lecture-fictive'], [verifyDefault, 'verification-fictive']]) {
      await field.fill(model);
      await field.locator('xpath=ancestor::form').getByRole('button', { name: 'Enregistrer', exact: true }).click();
      await page.getByText('Modèle par défaut enregistré.', { exact: true }).waitFor();
    }
    await page.reload();
    await readDefault.waitFor();
    assert.equal(await readDefault.inputValue(), 'lecture-fictive');
    assert.equal(await verifyDefault.inputValue(), 'verification-fictive');
    const demoResponse = page.waitForResponse(res => res.url().endsWith('/api/v1/demo'));
    await page.getByRole('button', { name: 'Charger le jeu fictif' }).click();
    assert.ok((await demoResponse).ok(), 'Le chargement du jeu fictif doit réussir.');
    await page.getByText('Variation d’un trinôme', { exact: true }).waitFor({ timeout: 30000 });
    await page.getByRole('link', { name: /Variation d’un trinôme/ }).click();
    await page.getByText('Référentiel applicable depuis 2026', { exact: false }).waitFor();
    await page.getByText('Banque d’activités de remédiation', { exact: true }).click();
    await page.getByRole('button', { name: 'Ajouter une activité', exact: true }).click();
    await page.getByLabel('Titre de l’activité').fill('Reprendre le calcul de dérivée');
    await page.getByLabel('Critère de l’activité').selectOption('Q1-C1');
    await page.getByLabel('Consigne de l’activité').fill('Dérivez chaque terme de x² − 4x + 3 avant de les additionner.');
    await page.getByLabel('Solution de l’activité').fill('La dérivée attendue est 2x − 4.');
    await page.getByLabel('Autoriser l’activité après relecture de la consigne et de la solution').check();
    await page.getByRole('button', { name: 'Enregistrer la banque d’activités' }).click();
    await page.getByText('Banque d’activités enregistrée.', { exact: true }).waitFor();
    await page.getByRole('navigation', { name: 'Étapes de l’évaluation' }).getByRole('link', { name: /Lecture/ }).click();
    await page.getByLabel('Filtrer les doutes par question').selectOption('Q1');
    await page.getByLabel('Filtrer les doutes par type de région').selectOption('text');
    const reasonFilter = page.getByLabel('Filtrer les doutes par motif');
    assert.ok(await reasonFilter.locator('option:not([value=""])').count());
    await reasonFilter.selectOption({ index: 1 });
    assert.ok(await page.getByRole('link', { name: /incertitude|Lecture à revoir/ }).count());
    await reasonFilter.selectOption('');
    await page.getByRole('link', { name: /incertitude|Lecture à revoir/ }).first().click();
    await page.getByRole('heading', { name: 'Transcription' }).waitFor({ timeout: 12000 });
    const copyUrl = page.url();
    const match = copyUrl.match(/copies\/(\d+)/);
    assert.ok(match);
    const copyId = match[1];
    const apiCopy = async () => (await (await page.request.get(TARGET_URL + '/api/v1/copies/' + copyId)).json()).copy;
    const original = await apiCopy();
    await page.screenshot({ path: PROOF + '/relecture.png', fullPage: true });
    if (health.migration >= 4) {
      const originalUrl = TARGET_URL + '/api/v1/pages/' + original.page_ids[0] + '/image';
      const scanBefore = await (await page.request.get(originalUrl)).body();
      await page.getByText('Aperçus d’image ajustés', { exact: true }).click();
      await page.getByLabel('Rotation de l’aperçu').selectOption('90');
      await page.getByLabel('Contraste de l’aperçu').fill('1.2');
      await page.getByLabel('Redressement de l’aperçu').fill('1.5');
      await page.getByLabel('Recadrer sur la région sélectionnée').check();
      await page.getByRole('button', { name: 'Préparer l’aperçu ajusté' }).click();
      await page.getByText('Aperçu prêt', { exact: true }).waitFor({ timeout: 15000 });
      const variant = page.getByRole('link', { name: /Ouvrir l’aperçu/ }).first();
      await variant.waitFor();
      const jpeg = await page.request.get(TARGET_URL + await variant.getAttribute('href'));
      assert.equal(jpeg.headers()['content-type'], 'image/jpeg');
      assert.ok((await jpeg.body()).subarray(0, 3).equals(Buffer.from([255,216,255])));
      assert.ok((await (await page.request.get(originalUrl)).body()).equals(scanBefore));
      await page.screenshot({ path: PROOF + '/apercu-ajuste.png', fullPage: true });
      await page.getByText('Aperçus d’image ajustés', { exact: true }).click();
    }
    const pageSelect = page.getByLabel('Page affichée');
    await page.evaluate(() => document.activeElement?.blur());
    await page.keyboard.press('ArrowRight');
    assert.equal(await pageSelect.inputValue(), String(original.page_ids[1]));
    await page.keyboard.press('Alt+ArrowDown');
    assert.equal(await pageSelect.inputValue(), String(original.page_ids[0]));
    await page.getByRole('button', { name: 'Agrandir', exact: true }).click();
    assert.equal(await page.getByRole('button', { name: /Zoom 125%/ }).innerText(), '125%');
    await page.getByRole('button', { name: /Zoom 125%/ }).click();
    const regionButton = page.getByRole('button', { name: 'Sélectionner la région Q1' }).first();
    await regionButton.click();
    assert.equal(await regionButton.getAttribute('aria-pressed'), 'true');

    const savedReading = () => page.waitForResponse(response =>
      response.ok() && (response.url().endsWith('/copies/' + copyId) && response.request().method() === 'PATCH'
        || response.url().endsWith('/copies/' + copyId + '/retouches/confirmer')));
    const completeReading = async (saved) => {
      const confirm = page.getByRole('button', { name: 'Confirmer la retouche', exact: true });
      if (await Promise.race([saved.then(() => false), confirm.waitFor({ timeout: 15000 }).then(() => true)])) {
        await page.getByLabel('Motif de la retouche', { exact: true }).fill('Comparer avec la ligne de la copie.');
        await confirm.click();
      }
      return saved;
    };
    const type = page.getByLabel('Type', { exact: true });
    assert.equal(await type.count(), 1);
    assert.equal(await page.getByRole('combobox', { name: 'Type', exact: true }).count(), 1);
    assert.equal(await type.evaluate(control => control.labels[0].textContent), 'Type');
    await type.selectOption('formula');
    const formulaSave = savedReading();
    await page.getByLabel('Présentation LaTeX').fill('x^2-4');
    await page.keyboard.press('Control+s');
    await completeReading(formulaSave);
    assert.equal((await apiCopy()).regions[0].presentation, 'x^2-4');
    await page.locator('.math-preview .katex').waitFor();
    await page.screenshot({ path: PROOF + '/lecture-latex.png', fullPage: true });
    const formulaUndo = savedReading();
    await page.getByRole('button', {name:'Annuler la dernière retouche'}).click();
    await completeReading(formulaUndo);
    assert.equal((await apiCopy()).regions[0].presentation, original.regions[0].presentation ?? '');

    await type.selectOption('code');
    const codeSave = savedReading();
    const exactCode = 'for n in range(10):\n    print(n)';
    await page.locator('.cm-content').fill(exactCode);
    await page.keyboard.press('Control+s');
    await completeReading(codeSave);
    assert.equal((await apiCopy()).regions[0].text, exactCode);
    await page.screenshot({ path: PROOF + '/lecture-python.png', fullPage: true });
    const codeUndo = savedReading();
    await page.getByRole('button', {name:'Annuler la dernière retouche'}).click();
    await completeReading(codeUndo);
    assert.equal((await apiCopy()).regions[0].text, original.regions[0].text);
    const originalType = savedReading();
    await type.selectOption(original.regions[0].kind);
    await completeReading(originalType);
    await page.screenshot({path: PROOF + '/navigation-et-editeurs.png', fullPage: true});
    const other = await context.newPage();
    await other.goto(copyUrl);
    await other.getByLabel('Transcription littérale').waitFor();
    const literalEdited = savedReading();
    await page.getByLabel('Transcription littérale').fill(original.regions[0].text + '\n');
    await completeReading(literalEdited);
    const validatedReading = savedReading();
    await page.getByRole('button', { name: 'Valider la lecture' }).click();
    await page.getByText('Lecture validée', { exact: true }).waitFor();
    await completeReading(validatedReading);
    await other.getByLabel('Transcription littérale').fill('Brouillon concurrent à arbitrer');
    await other.getByText('Conflit de version', { exact: true }).waitFor();
    assert.equal(await other.getByLabel('Transcription littérale').inputValue(), 'Brouillon concurrent à arbitrer');
    await other.screenshot({ path: PROOF + '/conflit-de-version.png', fullPage: true });
    await other.close();
    const kindSave = savedReading();
    await type.selectOption('formula');
    await completeReading(kindSave);
    const literalSave = savedReading();
    await page.getByRole('button', { name: 'Valider la lecture' }).click();
    await completeReading(literalSave);
    const invalidSave = savedReading();
    await page.getByLabel('Présentation LaTeX').fill('\\frac{');
    await page.getByText('Vérifiez la syntaxe LaTeX.', { exact: true }).waitFor();
    await completeReading(invalidSave);
    const disputedSave = savedReading();
    await page.getByLabel('Présentation LaTeX').fill('x=500');
    await page.getByLabel('Signaler une présentation discordante').check();
    await completeReading(disputedSave);
    await page.getByText('Présentation signalée. La correction utilise la transcription littérale validée.', { exact: true }).waitFor();
    assert.equal((await apiCopy()).regions[0].presentation_disputed, true);
    assert.equal(await page.locator('.math-preview').count(), 0);
    await page.screenshot({ path: PROOF + '/presentation-discordante.png', fullPage: true });
    const audited = await apiCopy();
    assert.equal(audited.regions[0].validated, true);
    assert.match(audited.regions[0].text, /\+/);
    await page.getByText('Nouveau scan de la page', { exact: true }).click();
    await page.getByLabel('Motif du nouveau scan').fill('Vérifier le bord de la page.');
    await page.getByRole('button', { name: 'Demander un nouveau scan' }).click();
    await page.getByText('Demande de nouveau scan enregistrée.', { exact: true }).waitFor();
    const rescanned = await apiCopy();
    assert.equal(rescanned.rescan_requests[0].reason, 'Vérifier le bord de la page.');
    assert.deepEqual(rescanned.regions, audited.regions);
    const splitRegion = savedReading();
    await page.getByRole('button', { name: 'Scinder la région', exact: true }).click();
    await completeReading(splitRegion);
    const divided = await apiCopy();
    assert.equal(divided.regions.length, rescanned.regions.length + 1);
    await page.locator('.region-tabs').getByRole('button').first().click();
    const merge = savedReading();
    await page.getByRole('button', { name: 'Fusionner avec la région suivante', exact: true }).click();
    await completeReading(merge);
    const reunited = await apiCopy();
    assert.equal(reunited.regions.length, rescanned.regions.length);
    assert.equal(reunited.regions[0].id, rescanned.regions[0].id);
    assert.equal(reunited.regions[0].validated, false);
    await page.getByText('Historique des retouches', { exact: true }).click();
    page.once('dialog', dialog => dialog.accept());
    await page.getByRole('button', { name: `Restaurer la lecture de la version ${rescanned.version}`, exact: true }).click();
    await page.getByText(`Lecture de la version ${rescanned.version} restaurée.`, { exact: true }).waitFor();
    assert.deepEqual((await apiCopy()).regions, rescanned.regions);
    await page.getByRole('navigation', { name: 'Étapes de la copie' }).getByRole('link', { name: 'Correction' }).click();
    await page.getByText('Méthode et production attendue', { exact: true }).click();
    await page.getByLabel('Points retenus', { exact: true }).fill('0,50');
    if (!await page.getByLabel('Preuve', { exact: true }).inputValue()) {
      await page.getByLabel('Preuve', { exact: true }).selectOption(audited.regions[0].id);
    }
    await page.getByLabel('Motif réutilisable').selectOption({ index: 2 });
    assert.match(await page.getByLabel('Motif de la décision').inputValue(), /Crédit partiel/);
    await page.getByLabel('Motif de la décision').fill('La dérivée change de signe mais le signe de la constante est erroné.');
    await page.getByLabel('Catégorie de l’erreur observée').selectOption('calculation');
    await page.getByRole('button', { name: 'Enregistrer les points' }).click();
    await page.getByText('Décision enregistrée.', { exact: true }).waitFor();
    const beforeAnnotation = await apiCopy();
    assert.equal(beforeAnnotation.decisions['Q1-C1'].error_kind, 'calculation');
    await page.getByLabel('Nouvelle annotation', { exact: true }).fill('Revoyez la dérivation de −4x. Vérifiez ensuite la position du minimum.');
    await page.getByLabel('Critère de la nouvelle annotation').selectOption('Q1-C1');
    const annotationCreated = savedReading();
    await page.getByRole('button', { name: 'Ajouter à la région sélectionnée' }).click();
    await annotationCreated;
    const savedAnnotation = await apiCopy();
    assert.equal(savedAnnotation.annotations[0].criterion_id, 'Q1-C1');
    assert.deepEqual(savedAnnotation.decisions, beforeAnnotation.decisions);
    const annotationTab = await context.newPage();
    await annotationTab.goto(page.url());
    const annotation = (tab) => tab.locator('.annotation-list details').first();
    await annotation(annotationTab).locator('summary').click();
    assert.equal(await annotation(annotationTab).getByLabel('Critère de cette annotation').inputValue(), 'Q1-C1');
    if (await annotation(page).getAttribute('open') === null) {
      await annotation(page).locator('summary').click();
    }
    const revisedAnnotation = 'Revoyez la dérivation de −4x. Vérifiez la position du minimum.';
    const annotationSaved = savedReading();
    await annotation(page).getByLabel('Texte').fill(revisedAnnotation);
    await annotationSaved;
    await annotation(annotationTab).getByLabel('Texte').fill('Annotation concurrente à arbitrer');
    await annotationTab.getByText('Conflit de version', { exact: true }).waitFor();
    assert.equal(await annotation(annotationTab).getByLabel('Texte').inputValue(), 'Annotation concurrente à arbitrer');
    assert.equal((await apiCopy()).annotations[0].text, revisedAnnotation);
    await annotationTab.screenshot({ path: PROOF + '/conflit-annotation.png', fullPage: true });
    await annotationTab.close();
    for (const criterion of ['', 'Q1-C1']) {
      const updated = savedReading();
      await annotation(page).getByLabel('Critère de cette annotation').selectOption(criterion);
      await updated;
      const state = await apiCopy();
      assert.equal(state.annotations[0].criterion_id, criterion || null);
      assert.equal(state.annotations[0].region_id, savedAnnotation.annotations[0].region_id);
      assert.equal(state.annotations[0].text, revisedAnnotation);
      assert.deepEqual(state.decisions, beforeAnnotation.decisions);
    }
    const placement = savedReading();
    await annotation(page).getByLabel('Surligner la région sur le PDF annoté').check();
    await annotation(page).getByLabel('Déplacer le repère dans la marge').check();
    await annotation(page).getByLabel('Position verticale du repère').fill('35');
    await placement;
    const placed = (await apiCopy()).annotations[0];
    assert.equal(placed.highlight, true);
    assert.equal(placed.margin_position, 0.35);
    assert.equal(placed.region_id, savedAnnotation.annotations[0].region_id);
    await page.screenshot({ path: PROOF + '/correction.png', fullPage: true });
    await page.getByRole('navigation', { name: 'Étapes de la copie' }).getByRole('link', { name: 'Validation' }).click();
    await page.getByRole('button', { name: 'Préparer un brouillon d’appréciation' }).click();
    await page.getByRole('button', { name: 'Charger dans l’appréciation' }).click();
    await page.waitForResponse(response => response.url().endsWith('/copies/' + copyId) && response.request().method() === 'PATCH' && response.ok());
    assert.match(await page.getByLabel('Appréciation').inputValue(), /signe de la constante/);
    await page.getByText('Activités de remédiation', { exact: false }).click();
    const added = page.waitForResponse(response => response.url().endsWith('/copies/' + copyId) && response.request().method() === 'PATCH' && response.ok());
    await page.getByRole('button', { name: 'Ajouter à l’appréciation', exact: true }).click();
    await added;
    const comment = await page.getByLabel('Appréciation').inputValue();
    assert.match(comment, /Dérivez chaque terme/);
    assert.doesNotMatch(comment, /La dérivée attendue est/);
    await page.screenshot({ path: PROOF + '/remediation.png', fullPage: true });
    async function preparedPdf(button) {
      const queued = page.waitForResponse(response => response.url().endsWith('/exports/pdf') &&
        response.request().method() === 'POST' && response.status() === 202);
      await button.click();
      const job = await (await queued).json();
      const [download] = await Promise.all([page.waitForEvent('download'),
        page.locator(`a[href$="/exports/pdf/${job.id}/download"]`).click()]);
      return download;
    }
    const provisionalPdf = await preparedPdf(page.getByRole('button', { name: 'Préparer le PDF provisoire', exact: true }));
    assert.match(provisionalPdf.suggestedFilename(), /brouillon/);
    await provisionalPdf.saveAs(PROOF + '/provisoire.pdf');
    await page.getByLabel('Appréciation').fill('Cette réponse montre un manque de travail.');
    await page.getByText('Formulations à relire', { exact: true }).waitFor();
    await page.screenshot({ path: PROOF + '/appreciation-a-relire.png', fullPage: true });
    await page.getByLabel('Appréciation').fill('Votre démarche est repérable. Reprenez le signe du terme constant de la dérivée.');
    await page.waitForResponse(response => response.url().endsWith('/copies/' + copyId) && response.request().method() === 'PATCH' && response.ok());
    await page.getByText('Formulations à relire', { exact: true }).waitFor({ state: 'hidden' });
    await page.getByRole('button', { name: 'Valider la copie' }).click();
    const annotated = await preparedPdf(page.getByRole('button', { name: 'Préparer le PDF annoté', exact: true }));
    await annotated.saveAs(PROOF + '/copie-annotee.pdf');
    assert.ok(fs.readFileSync(PROOF + '/copie-annotee.pdf').subarray(0, 4).equals(Buffer.from('%PDF')));
    const validated = await apiCopy();
    assert.equal(validated.score.grade, '5.00');
    assert.equal(validated.decisions['Q1-C1'].points, '0.50');
    const resultMetrics = page.locator('.report-metrics').first();
    const note = resultMetrics.getByText('Note sur 20', { exact: true }).locator('..').locator('strong');
    const total = resultMetrics.getByText('Points retenus', { exact: true }).locator('..').locator('strong');
    assert.equal(await note.innerText(), '5,00');
    assert.equal(await total.innerText(), '0,50 / 2');
    const prefix = TARGET_URL + '/api/v1/assessments/' + validated.assessment_id;
    const report = await (await page.request.get(prefix + '/report')).json();
    const reportCopy = report.rows.find(row => row.copy_id === validated.id);
    assert.equal(reportCopy.snapshot_id, validated.final_id);
    assert.equal(reportCopy.score.grade, '5.00');
    assert.equal(reportCopy.score.total, validated.decisions['Q1-C1'].points);
    assert.equal(reportCopy.score.maximum, '2');
    const exportsPage = await context.newPage();
    await exportsPage.goto(TARGET_URL + '/#/evaluations/' + validated.assessment_id + '/exports');
    const average = exportsPage.getByText('Moyenne sur 20', { exact: true }).locator('..').locator('strong');
    assert.equal(await average.innerText(), report.average.replace('.', ','));
    const csvDownload = exportsPage.waitForEvent('download');
    await exportsPage.getByRole('link', { name: 'Relevé CSV', exact: true }).click();
    const csvPath = PROOF + '/releve.csv';
    await (await csvDownload).saveAs(csvPath);
    const rows = Papa.parse(fs.readFileSync(csvPath, 'utf8'), { header: true, delimiter: ';', skipEmptyLines: true }).data;
    const csvCopy = rows.find(row => row.instantane === String(validated.final_id));
    assert.equal(csvCopy.note_sur_20, '5,00');
    assert.equal(csvCopy.points, '0,50');
    assert.equal(csvCopy.maximum, '2');
    assert.equal(csvCopy.statut, 'Validée');
    assert.equal(csvCopy.appreciation, validated.feedback);
    await exportsPage.screenshot({ path: PROOF + '/bilan-et-exports.png', fullPage: true });
    await exportsPage.close();
    const pdfText = execFileSync('pdftotext', [PROOF + '/copie-annotee.pdf', '-'], {encoding: 'utf-8'});
    assert.match(pdfText, /5,00\s*\/\s*20/);
    assert.match(pdfText, /0,50\s*\/\s*2/);
    assert.match(pdfText, new RegExp('Instantané ' + validated.final_id + '\\b'));
    fs.writeFileSync(PROOF + '/coherence-resultats.json', JSON.stringify({
      copie: validated.id, instantane: validated.final_id, critere: 'Q1-C1',
      points_retenus: validated.decisions['Q1-C1'].points, maximum: validated.score.maximum,
      note_ecran: await note.innerText(), csv: csvCopy, bilan: reportCopy, moyenne_classe: report.average,
    }, null, 2) + '\n');
    if (process.env.ATELIER_RECETTE_RESTART === '1') {
      const data = fs.realpathSync(process.env.ATELIER_DATA || '.');
      const endpoint = new URL(TARGET_URL);
      assert.ok(data.startsWith('/tmp/') && endpoint.hostname === '127.0.0.1'
        && endpoint.port === process.env.ATELIER_PORT && endpoint.port !== '8765',
        'Le redémarrage de recette vise uniquement une instance temporaire distincte.');
      execFileSync('./atelier', ['restart', '--no-browser'], {stdio: 'inherit'});
      await page.reload();
      await page.getByRole('button', { name: 'Préparer le PDF annoté', exact: true }).waitFor();
      assert.equal((await apiCopy()).final_id, validated.final_id);
    }
    if (health.isolation) {
      await page.getByRole('navigation', { name: 'Étapes de la copie' }).getByRole('link', { name: 'Correction' }).click();
      await page.getByText('Vérifications locales', { exact: true }).click();
      await page.getByLabel('Expression observée').fill('2*x + 4');
      await page.getByLabel('Expression de référence').fill('2*(x + 2)');
      await page.getByLabel('Variable (facultatif)').fill('x');
      const mathResponse = page.waitForResponse(res => res.url().endsWith('/checks/math') && res.ok());
      await page.getByRole('button', { name: 'Lancer en environnement isolé' }).click();
      const mathId = (await (await mathResponse).json()).id;
      await page.getByText('Traitement #' + mathId + ' · succeeded', { exact: true }).waitFor({ timeout: 15000 });
      const math = await (await page.request.get(TARGET_URL + '/api/v1/jobs/' + mathId)).json();
      assert.equal(math.result.status, 'equivalent');
      await page.getByRole('navigation', { name: 'Étapes de la copie' }).getByRole('link', { name: 'Validation' }).click();
    }
    await page.reload();
    await page.getByRole('button', { name: 'Préparer le PDF annoté', exact: true }).waitFor();
    await page.screenshot({ path: PROOF + '/validation.png', fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: PROOF + '/consultation-mobile.png', fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    await page.setViewportSize({ width: 1440, height: 1000 });

    const assessmentId = (await apiCopy()).assessment_id;
    await page.getByLabel('Appréciation').fill('Révision de l’appréciation en vue de sa validation par lot.');
    await page.waitForResponse(response => response.url().endsWith('/copies/' + copyId) && response.request().method() === 'PATCH' && response.ok());
    await page.goto(TARGET_URL + '/#/evaluations/' + assessmentId + '/validation');
    await page.getByRole('heading', { name: 'Validation de plusieurs copies' }).waitFor();
    page.once('dialog', dialog => dialog.accept());
    await page.getByRole('button', { name: 'Valider la sélection' }).click();
    await page.getByText('1 copie(s) validée(s), 0 à examiner.', { exact: true }).waitFor();
    await page.screenshot({ path: PROOF + '/validation-lot.png', fullPage: true });
    await page.goto(copyUrl.replace(/lecture(?:\?.*)?$/, 'validation'));
    await page.getByText('Versions validées', { exact: true }).click();
    const oldPdf = preparedPdf(page.getByRole('button', { name: /Préparer le PDF annoté · version/ }).last());
    assert.match((await oldPdf).suggestedFilename(), /copie-/);

    await page.getByText('Historique des retouches', { exact: true }).click();
    page.once('dialog', dialog => dialog.accept());
    const restored = page.waitForResponse(response => response.url().endsWith('/history/' + original.version + '/restore') && response.ok());
    await page.getByRole('button', { name: 'Restaurer la lecture de la version ' + original.version, exact: true }).click();
    await restored;
    const recovered = await apiCopy();
    assert.equal(recovered.regions[0].validated, false);
    assert.equal(recovered.regions[0].text, original.regions[0].text);
    assert.equal(recovered.finalized, false);

    const headers = { 'X-Atelier': '1' };
    assert.equal(recovered.page_ids.length, 2);
    const [firstPage, appendix] = recovered.page_ids;
    const split = await page.request.patch(TARGET_URL + '/api/v1/copies/' + copyId, {
      headers, data: { version: recovered.version, page_ids: [firstPage], complete: true },
    });
    assert.ok(split.ok());
    const separated = await page.request.post(TARGET_URL + '/api/v1/assessments/' + assessmentId + '/copies', {
      headers, data: { student_id: null, page_ids: [appendix], complete: true },
    });
    assert.ok(separated.ok());
    await page.goto(TARGET_URL + '/#/evaluations/' + assessmentId + '/documents');
    await page.getByText('Étalonnage du barème', { exact: true }).click();
    await page.getByLabel('Critère à étalonner').selectOption('Q1-C1');
    await page.getByText('Copies pour l’étalonnage', { exact: false }).click();
    const choices = page.locator('details').filter({ hasText: 'Étalonnage du barème' }).first().getByRole('checkbox');
    assert.equal(await choices.count(), 3);
    for (const choice of await choices.all()) await choice.check();
    await page.getByLabel('Règle commune').fill('Accepter un tableau de signes annoté si les variations sont repérables.');
    await page.getByLabel('Motif de l’arbitrage').fill('Règle commune décidée sur les trois copies fictives de recette.');
    await page.getByRole('button', { name: 'Vérifier l’impact de la règle' }).click();
    await page.getByText('3 copie(s) à réexaminer · 3 copie(s) d’étalonnage', { exact: true }).waitFor();
    await page.screenshot({ path: PROOF + '/calibration.png', fullPage: true });
    await page.getByRole('button', { name: 'Appliquer cette règle' }).click();
    await page.getByText('Règle d’étalonnage enregistrée.', { exact: true }).waitFor();
    const calibrated = await (await page.request.get(TARGET_URL + '/api/v1/assessments/' + assessmentId)).json();
    assert.match(calibrated.assessment.rubric[0].rules, /tableau de signes annoté/);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ copyId, verified: ['CSV UTF-8 à identifiants distincts', 'jeu fictif', 'retouche de transcription', 'arbitrage et saisie des points', 'conflit entre onglets', 'annotation', 'validation', 'PDF réel', 'réouverture', 'consultation mobile', 'source du référentiel', 'activité de remédiation validée et ajoutée à l’appréciation', 'brouillon d’appréciation', 'signalement de formulation non étayée', 'PDF provisoire', 'validation groupée', 'téléchargement d’un instantané antérieur', 'restauration de lecture', 'étalonnage sur trois copies', ...(health.migration >= 4 ? ['aperçu d’image ajusté par le worker'] : []), ...(health.isolation ? ['vérification symbolique confinée via worker'] : [])], migration: health.migration, grade: '5.00', proof: PROOF }));
  } catch (error) {
    await page.screenshot({ path: PROOF + '/echec.png', fullPage: true });
    console.error(errors);
    throw error;
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
