import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import ts from 'typescript';

const espace = '\u00a0';

export function ponctuation(texte, joindre = true) {
  const source = joindre ? texte.replace(/(?<=[\p{L}\p{N}»)])([:;?!])(?=\s|["'`”’]|$)/gu, `${espace}$1`) : texte;
  return source.replace(/([^\s\u00a0\u202f])[ \t]+([:;?!])/gu, `$1${espace}$2`)
    .replace(/«[ \t]*(?=\P{White_Space})/gu, `«${espace}`)
    .replace(/(?<=\P{White_Space})[ \t]*»/gu, `${espace}»`)
    .replace(/(?<![\d.,])([01](?:,\d+)?)[ \t\u00a0\u202f]+points\b/gu, '$1 point')
    .replace(/\b0 questions revalorisées\b/gu, '0 question revalorisée');
}

const attributsTextuels = new Set(['aria-label', 'alt', 'title', 'placeholder']);
const phrase = texte => /[À-ÿ’«»]|\p{L}\s+\p{L}/u.test(texte);

function jinja(fragment) {
  return fragment.replace(/(['"])((?:(?!\1)[^\\]|\\.)*)\1/gu, (_, guillemet, valeur) =>
    `${guillemet}${ponctuation(valeur, phrase(valeur))}${guillemet}`);
}

function texteHtml(source) {
  const jetons = [];
  const masquer = contenu => `\uE000${jetons.push(contenu) - 1}\uE001`;
  return source
    .replace(/\{\{[\s\S]*?\}\}|\{%[\s\S]*?%\}|\{#[\s\S]*?#\}/g, contenu => masquer(jinja(contenu)))
    .replace(/<(code|pre)\b[^>]*>[\s\S]*?<\/\1>/gi, masquer)
    .replace(/<[^>]*>/g, balise => masquer(balise.replace(/((?:aria-label|alt|title|placeholder)=")(.*?)(")/g,
      (_, debut, texte, fin) => debut + ponctuation(texte) + fin)))
    .split(/(\uE000\d+\uE001)/u).map(fragment => /^\uE000/u.test(fragment) ? fragment : ponctuation(fragment)).join('')
    .replace(/\uE000(\d+)\uE001/gu, (_, index) => {
      let resultat = jetons[Number(index)];
      while (/\uE000\d+\uE001/u.test(resultat)) resultat = resultat.replace(/\uE000(\d+)\uE001/gu, (match, local) => jetons[Number(local)]);
      return resultat;
    });
}

function texteJsx(source, fichier) {
  const module = ts.createSourceFile(fichier, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const changements = [];
  function parcourir(noeud) {
    if (ts.isJsxText(noeud) || ts.isStringLiteral(noeud) || ts.isNoSubstitutionTemplateLiteral(noeud)
      || ts.isTemplateHead(noeud) || ts.isTemplateMiddle(noeud) || ts.isTemplateTail(noeud)) {
      const debut = ts.isJsxText(noeud) ? noeud.getFullStart() : noeud.getStart(module);
      const original = source.slice(debut, noeud.end);
      const parent = noeud.parent;
      const texteVisible = ts.isJsxText(noeud) || ts.isJsxAttribute(parent) && attributsTextuels.has(parent.name.getText(module));
      const estCode = ts.isJsxText(noeud) && ts.isJsxElement(parent) && /^(?:code|pre)$/.test(parent.openingElement.tagName.getText(module));
      const corrige = estCode ? original : ponctuation(original, texteVisible || phrase(original));
      if (corrige !== original) changements.push([debut, noeud.end, corrige]);
    }
    ts.forEachChild(noeud, parcourir);
  }
  parcourir(module);
  for (const [debut, fin, corrige] of changements.toReversed()) source = source.slice(0, debut) + corrige + source.slice(fin);
  return source;
}

export function verifierTypographie(corriger = false) {
  const erreurs = [];
  for (const [dossier, extension] of [['./src/', '.tsx'], ['../circuit/templates/', '.html']]) {
    const base = new URL(dossier, import.meta.url);
    for (const entree of readdirSync(base, { withFileTypes: true })) {
      if (!entree.isFile() || !entree.name.endsWith(extension)) continue;
      const url = new URL(entree.name, base);
      const source = readFileSync(url, 'utf8');
      const destination = extension === '.html' ? texteHtml(source) : texteJsx(source, entree.name);
      if (source === destination) continue;
      const lignes = destination.split('\n');
      source.split('\n').forEach((ligne, index) => {
        if (lignes[index] !== ligne) erreurs.push(`${dossier}${entree.name}:${index + 1}`);
      });
      if (corriger) writeFileSync(url, destination);
    }
  }
  return erreurs;
}

const jargon = /(?<![\p{L}\p{N}_])(?:prévols?|réserves?|réserver|issues?\s+distantes?\s+inconnues?)(?![\p{L}\p{N}_])|(?<![\p{L}\p{N}_])tâche\s*(?:n[°º]\s*|#\s*)?(?:\d|\{)/iu;

function detailsPeutEtreOuvert(ouverture) {
  return ouverture.attributes.properties.some(propriete => {
    if (ts.isJsxSpreadAttribute(propriete)) return true;
    if (!ts.isIdentifier(propriete.name) || propriete.name.text !== 'open') return false;
    const valeur = propriete.initializer;
    return !valeur || !ts.isJsxExpression(valeur) || valeur.expression?.kind !== ts.SyntaxKind.FalseKeyword;
  });
}

export function jargonVisible(source, fichier) {
  const module = ts.createSourceFile(fichier, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const erreurs = new Set();
  function parcourir(noeud) {
    if (ts.isJsxElement(noeud)) {
      const ouverture = noeud.openingElement;
      const balise = ouverture.tagName.getText(module);
      if (balise === 'code') return;
      if (balise === 'details' && !detailsPeutEtreOuvert(ouverture)) {
        parcourir(ouverture);
        const resume = noeud.children.find(enfant => ts.isJsxElement(enfant)
          && enfant.openingElement.tagName.getText(module) === 'summary');
        if (resume) parcourir(resume);
        return;
      }
    }
    if (ts.isJsxText(noeud) || ts.isStringLiteral(noeud) || ts.isNoSubstitutionTemplateLiteral(noeud)
        || ts.isTemplateHead(noeud) || ts.isTemplateMiddle(noeud) || ts.isTemplateTail(noeud)) {
      const jsx = ts.isJsxText(noeud);
      const debut = jsx ? noeud.getFullStart() : noeud.getStart(module);
      const suivant = jsx ? noeud.parent.children[noeud.parent.children.indexOf(noeud) + 1] : undefined;
      const interpolation = (suivant && ts.isJsxExpression(suivant)) || ts.isTemplateHead(noeud) || ts.isTemplateMiddle(noeud);
      const correspondance = jargon.exec(noeud.text + (interpolation ? '{' : ''));
      if (correspondance) {
        const { line } = module.getLineAndCharacterOfPosition(debut + correspondance.index);
        erreurs.add(`${fichier}:${line + 1}`);
      }
    }
    ts.forEachChild(noeud, parcourir);
  }
  parcourir(module);
  return [...erreurs];
}

export function verifierVocabulaire() {
  const dossier = new URL('./src/', import.meta.url);
  return readdirSync(dossier, { withFileTypes: true }).filter(entree => entree.isFile() && /\.tsx?$/u.test(entree.name))
    .flatMap(({ name }) => jargonVisible(readFileSync(new URL(name, dossier), 'utf8'), `./src/${name}`));
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const corriger = process.argv.includes('--corriger');
  const erreurs = [...verifierTypographie(corriger), ...verifierVocabulaire()];
  if (!corriger && erreurs.length) {
    process.stderr.write(erreurs.join('\n') + '\n');
    process.exitCode = 1;
  }
}
