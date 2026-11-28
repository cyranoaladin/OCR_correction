import { CacheUsage, CostBreakdown, type ReceiptAmounts, type TokenUsage } from './provider-receipt.tsx';
import { useEffect, useRef, useState } from 'react';
import { api } from './api.ts';
import { ButtonLink, Feedback, Loading, Section, Tag, useAction, useResource } from './ui.tsx';

type Compte = { configured: boolean; label: string; project: string | null; stamp: string | null };
type Budget = {
  limit: string; used: string; reserved: string; remaining: string; unknown: string; version: number; unknown_attempts: number;
};
type Recu = ReceiptAmounts & {
  request_id?: string | null; response_id?: string | null; status?: string; model?: string;
  consumption?: TokenUsage | null;
};
type Tache = {
  id: number; model: string; state: string; estimate: string; cost_estimate?: string | null; calculated_cost_usd: string | null;
  consumption_unknown: boolean; late_response?: boolean; error: string | null; receipt: Recu | null; deposit_pending: boolean;
  can_cancel: boolean; restored_provider_hold: boolean; resultat_ecarte: boolean;
};
type Statut = {
  provider: 'openai'; account: Compte; model: string | null; models: string[]; qualified_models: string[]; budget: Budget;
  job: Tache | null; available: boolean; reason: string | null; evaluation_id: string | null;
};
type Prevol = {
  model: string; estimate: string; preview_token: string; account: Compte; budget: Budget;
  pages: { page_pdf: number; name: string; sha256: string }[]; references: Record<string, string>;
  cost_estimate: string | null; maximum_sends: number; send_blocker: string | null;
};

const etats: Record<string, string> = {
  queued: 'En file', running: 'En cours', paused: 'En pause', pausing: 'Mise en pause', awaiting_network: 'En attente du réseau',
  cancelling: 'Annulation en cours', cancelled: 'Annulé', succeeded: 'Terminé', awaiting_review: 'À vérifier',
  failed: 'Échec', outcome_unknown: 'Réponse non confirmée', budget: 'Budget insuffisant',
};
const etatsActifs = new Set(['queued', 'running', 'paused', 'pausing', 'cancelling', 'awaiting_network']);
const documents: Record<string, string> = {subject: 'Sujet', correction: 'Corrigé', bareme: 'Barème', instructions: 'Consignes'};
const files = new Set(['toutes', 'a_noter', 'brouillon', 'attente_ia', 'verification_disponible', 'verification_refusee',
  'arbitrage', 'bilan_a_relire', 'revision_a_valider', 'bilan_valide', 'alteree']);

function retourPoste(poste: string, file?: string, copie?: string) {
  const url = copie ? `${poste}copie/${encodeURIComponent(copie)}` : poste;
  return file && files.has(file) ? `${url}?etat=${file}` : url;
}

type Memoire = 'localStorage' | 'sessionStorage';

function lireMemo(espace: Memoire, cle: string) {
  try { return JSON.parse(window[espace].getItem(cle) ?? 'null') as Record<string, unknown> | null; }
  catch { return null; }
}

function ecrireMemo(espace: Memoire, cle: string, valeur: Record<string, unknown> | null) {
  try {
    if (valeur) window[espace].setItem(cle, JSON.stringify(valeur));
    else window[espace].removeItem(cle);
  } catch {
    // Certains navigateurs bloquent le stockage local.
  }
}

function montantPositif(valeur: string) {
  return /^(?:[0-9]{1,6}(?:\.[0-9]{1,6})?|\.[0-9]{1,6})$/.test(valeur) && Number(valeur) > 0;
}

function dollars(valeur: string | null | undefined) {
  return valeur == null ? 'Indisponible' : `${String(valeur).replace('.', ',')} USD`;
}

function BudgetActuel({ budget }: { budget: Budget }) {
  return <div className="report-metrics compact" aria-label="Budget local de l’API">
    <div><span>Plafond</span><strong>{dollars(budget.limit)}</strong></div>
    <div><span>Imputé</span><strong>{dollars(budget.used)}</strong></div>
    <div><span>Réservé</span><strong>{dollars(budget.reserved)}</strong></div>
    <div><span>Disponible</span><strong>{dollars(budget.remaining)}</strong></div>
  </div>;
}

function TacheCircuit({ job, poste, copie, file, deposer, annuler, occupe }: {
  job: Tache; poste: string; copie?: string; file?: string; deposer: () => void; annuler: () => void; occupe: boolean;
}) {
  const interrompue = job.state === 'outcome_unknown';
  const tardive = interrompue && job.late_response === true;
  const inconnue = interrompue && !tardive;
  const recu = job.receipt;
  const controle = retourPoste(poste, file, copie);
  return <div className="form-stack" aria-label="Suivi de la vérification" data-circuit-verification-job>
    <div className="row"><Tag tone={inconnue ? 'warn' : undefined}>{tardive ? 'Réponse tardive reçue' : etats[job.state] ?? 'État à vérifier'}</Tag>
      <strong>Vérification avec {job.model}</strong></div>
    {job.resultat_ecarte ? <p>La vérification a été écartée. Vous pouvez préparer une nouvelle vérification.</p>
      : job.deposit_pending ? <p>La réponse est prête à être enregistrée sur ce poste.</p>
      : tardive ? <p>La réponse tardive a été conservée sans application.</p>
      : inconnue && <p className="hint">Le service n’a pas confirmé le résultat. Consultez le budget et le reçu avant un nouvel envoi.</p>}
    {job.restored_provider_hold && <p className="hint">Annulez l’ancien envoi en attente avant de préparer un nouvel aperçu.</p>}
    {!tardive && <Feedback error={job.error || undefined}/>}
    <CostBreakdown amounts={{...recu, cost_estimate: recu?.cost_estimate ?? job.cost_estimate,
      local_reserved_estimate: recu?.local_reserved_estimate ?? job.estimate,
      calculated_cost_usd: recu?.calculated_cost_usd ?? job.calculated_cost_usd}}/>
    <details className="details-block"><summary>Détails techniques</summary>
      <p>Identifiant local <code>{job.id}</code></p>
      {tardive && <p>État à l’interruption · {etats[job.state]}{job.error && ` · ${job.error}`}</p>}
      {recu?.request_id && <p>Requête <code>{recu.request_id}</code></p>}
      {recu?.response_id && <p>Réponse <code>{recu.response_id}</code></p>}
      {recu?.status && <p>Statut du reçu {etats[recu.status] ?? recu.status}</p>}
      <CacheUsage usage={recu?.consumption}/>
      {recu?.consumption && <p>Jetons rapportés · entrée {recu.consumption.input_tokens ?? '—'} · sortie {recu.consumption.output_tokens ?? '—'} · total {recu.consumption.total_tokens ?? '—'}</p>}
    </details>
    <div className="row">
      {copie && job.deposit_pending && <button type="button" className="primary" disabled={occupe} onClick={deposer}>Déposer la réponse reçue</button>}
      {job.can_cancel && <button type="button" disabled={occupe} onClick={annuler}>Annuler l’envoi en attente</button>}
      {copie && ['succeeded', 'awaiting_review'].includes(job.state) && <a className="button" href={controle}>Relire la copie dans le poste</a>}
    </div>
  </div>;
}

function DossierPrevol({ prevol, poste, copie }: { prevol: Prevol; poste: string; copie?: string }) {
  const references = Object.entries(prevol.references ?? {});
  return <div className="form-stack" data-circuit-verification-preview>
    <div className="notice caution" role="status"><div>
      <strong>{prevol.maximum_sends === 1 ? 'Un envoi maximum' : `${prevol.maximum_sends} envoi(s) maximum`}</strong>
      <p>Projet {prevol.account.project || prevol.account.label} · modèle {prevol.model}</p>
      <p>Montant à prévoir {dollars(prevol.estimate)} · coût estimé {dollars(prevol.cost_estimate)} · budget disponible {dollars(prevol.budget.remaining)}</p>
      {prevol.send_blocker && <p>{prevol.send_blocker}</p>}
    </div></div>
    {!!prevol.pages.length && <ul className="details-block" aria-label={copie ? 'Pages masquées à envoyer' : 'Pages de l’essai fictif'}>{prevol.pages.map(page => <li key={page.page_pdf}>
      <strong>Page {page.page_pdf}</strong>{' '}
      {copie && /^p\d{2}_vue\.jpg$/.test(page.name) && <a className="text-link" target="_blank" rel="noreferrer"
        href={`${poste}page/${encodeURIComponent(copie)}/${encodeURIComponent(page.name)}`}>Relire le scan</a>}
    </li>)}</ul>}
    {Boolean(references.length || prevol.pages.length) && <details className="details-block"><summary>Détails techniques de l’aperçu</summary>
      <ul>
        {references.map(([role, sha]) => <li key={role}>{documents[role] ?? role} · <code>{sha}</code></li>)}
        {prevol.pages.map(page => <li key={page.page_pdf}>Page {page.page_pdf} · <code>{page.name}</code> · <code>{page.sha256}</code></li>)}
      </ul>
    </details>}
    {copie && <p className="hint">La demande emporte les références indiquées et les scans masqués. Les points du professeur, les commentaires et les bilans restent sur le poste.</p>}
  </div>;
}

export function CircuitVerification({ assessmentId, copie, poste, file, directe = false, confirmerLot }: {
  assessmentId: number; copie?: string; poste: string; file?: string; directe?: boolean;
  confirmerLot?: (copie: string, jobId: number) => void;
}) {
  const qualification = !copie;
  const endpoint = `/assessments/${assessmentId}/circuit/verification${qualification ? '-qualification' : '/' + encodeURIComponent(copie)}`;
  const suivi = useResource<Statut>(endpoint, 2400);
  const action = useAction();
  const { run: preparerApercu, loading: actionEnCours } = action;
  const [catalogue, setCatalogue] = useState<{ stamp: string | null; models: string[] }>();
  const [choisi, setChoisi] = useState<string>();
  const [reserve, setReserve] = useState('');
  const [prevol, setPrevol] = useState<Prevol>();
  const [soumise, setSoumise] = useState<Tache>();
  const dernierePreparation = useRef('');
  const reserveModifiee = useRef(false);
  const attenteRetour = useRef<number | undefined>(undefined);
  const statut = suivi.data;
  const clePreferences = `atelier:verif:${assessmentId}`;
  const cleRetour = `atelier:verif:retour:${assessmentId}:${copie ?? ''}`;
  const nonObservee = soumise && (soumise.id !== statut?.job?.id
    || (soumise.state === 'succeeded' && statut?.job?.deposit_pending)
    || (soumise.state === 'cancelled' && statut?.job?.can_cancel));
  const job = nonObservee ? soumise : statut?.job;

  useEffect(() => {
    if (soumise && !nonObservee) setSoumise(undefined);
  }, [soumise, nonObservee]);

  const memo = !qualification && statut && lireMemo('localStorage', clePreferences);
  const prefs = memo && memo.evaluation_id === statut?.evaluation_id && memo.stamp === statut?.account.stamp ? memo : null;
  const repli = prefs && typeof prefs.reserve === 'string' && montantPositif(prefs.reserve) ? prefs.reserve : undefined;
  const modelesCatalogue = catalogue && catalogue.stamp === statut?.account.stamp ? catalogue.models : [];
  const models = Array.from(new Set([...(statut?.models ?? []), ...(statut?.qualified_models ?? []), ...modelesCatalogue])).sort();
  const admissibles = qualification ? models : statut?.qualified_models ?? [];
  const recommande = typeof prefs?.model === 'string' && admissibles.includes(prefs.model) ? prefs.model : statut?.model;
  const model = choisi ?? (recommande && admissibles.includes(recommande) ? recommande
    : directe && admissibles.length === 1 ? admissibles[0] : '');
  const estimate = reserve.trim().replace(',', '.');
  const envoiBloque = Boolean(job && (etatsActifs.has(job.state) || job.deposit_pending
    || (!qualification && job.state === 'succeeded' && !job.resultat_ecarte)));
  const apte = statut?.account.configured && statut.available && !suivi.error && !envoiBloque && admissibles.includes(model)
    && (montantPositif(estimate) || (!qualification && !estimate));
  const budget = statut?.budget;
  const prevolCourant = prevol && budget && prevol.account.stamp === statut?.account.stamp
    && prevol.budget.version === budget.version && prevol.budget.limit === budget.limit
    && prevol.budget.used === budget.used && prevol.budget.reserved === budget.reserved;

  useEffect(() => {
    if (!directe || !statut || !budget || !apte || actionEnCours || (prevol && prevolCourant)) return;
    if (job && !job.resultat_ecarte && ['outcome_unknown', 'failed'].includes(job.state)) return;
    const cle = JSON.stringify([endpoint, model, statut.account.stamp, budget.version, budget.used, budget.reserved]);
    if (dernierePreparation.current === cle) return;
    dernierePreparation.current = cle;
    setPrevol(undefined);
    void preparerApercu(async () => {
      const apercu = await api<Prevol>(endpoint + '/preview', 'POST', {
        model, estimate: reserveModifiee.current ? estimate || undefined : undefined, fallback_estimate: repli,
      });
      setPrevol(apercu);
      setReserve(apercu.estimate);
    });
  }, [directe, endpoint, statut, budget, model, job, apte, actionEnCours, prevol, prevolCourant, estimate, repli, preparerApercu]);

  useEffect(() => {
    if (!directe || confirmerLot || !copie || !statut || statut.job?.state !== 'succeeded' || statut.job.resultat_ecarte) return;
    const retour = lireMemo('sessionStorage', cleRetour);
    const attendu = attenteRetour.current ?? (retour?.evaluation_id === statut.evaluation_id ? retour?.id : undefined);
    if (attendu !== statut.job.id) return;
    ecrireMemo('sessionStorage', cleRetour, null);
    window.location.assign(retourPoste(poste, file, copie));
  }, [directe, confirmerLot, copie, statut, cleRetour, poste, file]);

  const titre = qualification ? 'Essai sur une copie fictive' : `Vérification IA · copie ${copie}`;
  if (!statut) return <Section title={titre}>{suivi.error ? <><Feedback error={suivi.error}/><button type="button" onClick={suivi.refresh}>Réessayer</button></> : <Loading/>}</Section>;

  function modifierTache(id: number, operation: 'deposit' | 'cancel') {
    setPrevol(undefined);
    const message = operation === 'deposit' ? 'La réponse est déposée dans le poste enseignant.' : 'La réservation est annulée.';
    void action.run(async () => {
      try {
        setSoumise(await api<Tache>(`${endpoint}/${operation}`, 'POST', { job_id: id }));
      } finally {
        suivi.refresh();
      }
    }, message);
  }

  return <Section title={titre} actions={<Tag>OpenAI Responses API</Tag>}>
    <div className="form-stack">
      <div className="row"><ButtonLink to="/parametres">Projet API et budget</ButtonLink>
        {copie && <a className="button" href={retourPoste(poste, file, copie)}>Revenir à la copie</a>}</div>
      {qualification && <p>Faites un essai avec une copie fictive avant d’envoyer une copie d’élève.</p>}
      <p>{statut.account.configured ? `Projet ${statut.account.project || statut.account.label}` : 'Configurez la clé du projet API dans Paramètres.'}</p>
      <BudgetActuel budget={statut.budget}/>
      {statut.budget.unknown_attempts > 0 && <p>Envois sans réponse confirmée · {statut.budget.unknown_attempts}</p>}
      {!statut.available && statut.reason && <p className="notice caution" role="status">{statut.reason}</p>}
      {job && <TacheCircuit job={job} poste={poste} copie={copie} file={file} occupe={action.loading}
        deposer={() => modifierTache(job.id, 'deposit')} annuler={() => modifierTache(job.id, 'cancel')}/>}
      <div className="row"><button type="button" disabled={!statut.account.configured || action.loading || envoiBloque}
        onClick={() => {
          setPrevol(undefined);
          void action.run(async () => {
            const charge = await api<{ models: Array<string | { id: string }> }>('/providers/openai/models');
            setCatalogue({ stamp: statut.account.stamp, models: charge.models.map(item => typeof item === 'string' ? item : item.id) });
          }, 'Catalogue chargé.');
        }}>Charger le catalogue du projet</button></div>
      <form className="form-stack" onSubmit={event => {
        event.preventDefault();
        if (!apte || action.loading || prevol && (!prevolCourant || prevol.send_blocker || prevol.maximum_sends !== 1)) return;
        if (!prevol) {
          void action.run(async () => {
            const apercu = await api<Prevol>(endpoint + '/preview', 'POST', { model, estimate: estimate || undefined });
            setPrevol(apercu);
            setReserve(apercu.estimate);
          });
          return;
        }
        const confirmation = { model: prevol.model, estimate: prevol.estimate, preview_token: prevol.preview_token };
        setPrevol(undefined);
        void action.run(async () => {
          try {
            const envoyee = await api<Tache>(endpoint + '/confirm', 'POST', confirmation);
            setSoumise(envoyee);
            if (copie) {
              ecrireMemo('localStorage', clePreferences, { evaluation_id: statut.evaluation_id, stamp: statut.account.stamp,
                model: confirmation.model, reserve: reserveModifiee.current ? confirmation.estimate : (repli ?? confirmation.estimate) });
              if (confirmerLot) confirmerLot(copie, envoyee.id);
              else if (directe) {
                attenteRetour.current = envoyee.id;
                ecrireMemo('sessionStorage', cleRetour, { evaluation_id: statut.evaluation_id, id: envoyee.id });
              }
            }
          } finally {
            suivi.refresh();
          }
        }, 'L’envoi est confirmé.');
      }}>
        <div className="fields">
          <label>{qualification ? 'Modèle à essayer' : 'Modèle de vérification'}<select required value={model} disabled={!statut.account.configured || envoiBloque || action.loading}
            onChange={event => { setChoisi(event.target.value); setPrevol(undefined); }}>
            <option value="">Choisir un modèle</option>
            {models.map(item => <option key={item} value={item} disabled={!admissibles.includes(item)}>{item}{!admissibles.includes(item) ? ' · essai requis' : ''}</option>)}
          </select></label>
          <label>{qualification ? 'Montant à prévoir pour l’essai (USD)' : 'Montant à prévoir pour cet envoi (USD)'}
            <input required={qualification} inputMode="decimal" value={reserve} maxLength={13} disabled={!statut.account.configured || envoiBloque || action.loading}
              onChange={event => { reserveModifiee.current = true; setReserve(event.target.value); setPrevol(undefined); }}/></label>
        </div>
        {!qualification && statut.account.configured && !statut.qualified_models.length && <p className="hint">Essayez un modèle de ce projet sur la copie fictive.</p>}
        {directe && !statut.qualified_models.length && <ButtonLink to={`/evaluations/${assessmentId}/circuit`}>Ouvrir l’essai fictif</ButtonLink>}
        {prevol && (prevolCourant ? <DossierPrevol prevol={prevol} poste={poste} copie={copie}/>
          : <p className="notice caution" role="status">Le projet ou le budget a changé. Préparez un nouvel aperçu avant de confirmer.</p>)}
        <div className="row">
          <button className="primary" disabled={!apte || action.loading || Boolean(prevol && (!prevolCourant || prevol.send_blocker || prevol.maximum_sends !== 1))}>
            {prevol ? qualification ? 'Lancer l’essai fictif' : 'Confirmer et lancer la vérification' : qualification ? 'Préparer l’essai fictif' : 'Préparer l’aperçu'}
          </button>
          {prevol && <button type="button" disabled={action.loading} onClick={() => setPrevol(undefined)}>Fermer l’aperçu</button>}
        </div>
      </form>
      <Feedback error={action.error || suivi.error} message={action.message}/>
    </div>
  </Section>;
}

type FileVerification = { evaluation_id: string; codes: string[] };

function SuiviLot({ assessmentId, copie, jobId, poste, file }: {
  assessmentId: number; copie: string; jobId: number; poste: string; file?: string;
}) {
  const suivi = useResource<Statut>(`/assessments/${assessmentId}/circuit/verification/${encodeURIComponent(copie)}`, 2400);
  const job = suivi.data?.job;
  return <li className="row"><strong>{copie}</strong>
    <span>{job?.id === jobId ? etats[job.state] ?? 'État à vérifier' : 'Envoi confirmé'}</span>
    <a className="text-link" href={retourPoste(poste, file, copie)}>Ouvrir {copie}</a>
  </li>;
}

export function LotVerification({ assessmentId, poste, file }: { assessmentId: number; poste: string; file?: string }) {
  const liste = useResource<FileVerification>(`/assessments/${assessmentId}/circuit/verification-queue`, 3500);
  const [selection, setSelection] = useState<string[]>([]);
  const [aPreparer, setAPreparer] = useState<string[]>([]);
  const [envoyees, setEnvoyees] = useState<{ copie: string; jobId: number }[]>([]);
  const disponibles = liste.data?.codes ?? [];
  const choisies = disponibles.filter(copie => selection.includes(copie));
  const courante = aPreparer[0];
  function suivante(code: string) {
    setAPreparer(precedentes => precedentes.filter(copie => copie !== code));
    setSelection(choix => choix.filter(copie => copie !== code));
    liste.refresh();
  }
  return <>
    <Section title="Vérifier plusieurs copies">
      <div className="form-stack">
        <p>Choisissez les copies à vérifier. Vous confirmez chaque envoi après avoir relu les pages et le montant réservé.</p>
        <p><a className="button" href={retourPoste(poste, file)}>Reprendre la file de correction</a></p>
        {!liste.data && !liste.error && <Loading/>}
        <Feedback error={liste.error}/>
        {!courante && liste.data && <>
          {disponibles.length ? <fieldset className="form-stack">
            <legend>Copies verrouillées à vérifier</legend>
            {disponibles.map(copie => <label key={copie} className="check">
              <input type="checkbox" checked={selection.includes(copie)} onChange={event => setSelection(choix =>
                event.target.checked ? [...choix, copie] : choix.filter(code => code !== copie))}/>
              Copie {copie}
            </label>)}
          </fieldset> : <p>Aucune copie ne peut être envoyée depuis cette file pour le moment.</p>}
          {!!disponibles.length && <p><button type="button" className="primary" disabled={!choisies.length || Boolean(liste.error)}
            onClick={() => setAPreparer(choisies)}>Préparer la vérification de {choisies.length} {choisies.length === 1 ? 'copie' : 'copies'}</button></p>}
        </>}
        {courante && <div className="row"><span role="status">{aPreparer.length} {aPreparer.length === 1 ? 'copie reste' : 'copies restent'} à revoir.</span>
          <button type="button" onClick={() => suivante(courante)}>Passer cette copie</button></div>}
        {!!envoyees.length && <ul aria-label="Suivi des envois confirmés">
          {envoyees.map(item => <SuiviLot key={item.jobId} assessmentId={assessmentId} poste={poste} file={file} {...item}/>)}
        </ul>}
      </div>
    </Section>
    {courante && <CircuitVerification key={courante} assessmentId={assessmentId} copie={courante} poste={poste} file={file} directe
      confirmerLot={(copie, jobId) => {
        setEnvoyees(items => [...items, { copie, jobId }]);
        suivante(copie);
      }}/>}
  </>;
}
