const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const { readFileSync } = require('node:fs');
const path = require('node:path');

const racine = path.resolve(__dirname, '../..');
const distParDefaut = path.join(racine, 'frontend/dist');

function verifierBuild(dist = distParDefaut) {
  execFileSync(process.env.CIRCUIT_PYTHON || 'python3',
    [path.join(racine, 'backend/atelier/frontend_build.py'), 'check', '--dist', dist], { stdio: 'inherit' });
}

async function verifierBuildServi(origine, dist = distParDefaut) {
  const { actifs } = JSON.parse(readFileSync(path.join(dist, 'build-manifest.json'), 'utf8'));
  const fichiers = Object.keys(actifs).filter(fichier => fichier === 'index.html' || /\.(?:js|css)$/.test(fichier));
  await Promise.all(fichiers.map(async fichier => {
    const url = new URL(fichier === 'index.html' ? '/' : `/${fichier}`, origine);
    const reponse = await fetch(url, { redirect: 'error', signal: AbortSignal.timeout(5000) });
    assert.ok(reponse.ok, `Fichier de compilation non servi : ${fichier} (${reponse.status}).`);
    const empreinte = createHash('sha256').update(Buffer.from(await reponse.arrayBuffer())).digest('hex');
    assert.equal(empreinte, actifs[fichier], `Compilation servie discordante : ${fichier}.`);
  }));
}

module.exports = { verifierBuild, verifierBuildServi };
