import { useState } from 'react';
import { ArrowRight } from 'lucide-react';
import { api, fileForm } from './api.ts';
import { ConsignesCircuit } from './circuit-instructions.tsx';
import { CircuitVerification, LotVerification } from './circuit-verification.tsx';
import { ButtonLink, Feedback, Loading, Section, Tag, useAction, useCibleReparation, useResource } from './ui.tsx';

type Instructions = { version: number; instructions: string[] };
type CopieExclue = { code: string; submission_id: number; reason: string; repair_link: string };
type CopieCandidate = Omit<CopieExclue, 'reason' | 'repair_link'> & { reason: string | null; revision: string | null; repair_link: string | null };
type Preparation = {
  active: boolean;
  url: string | null;
  readiness: { ready: boolean; issues: string[]; issue_links: Record<string, string>; copies: number; total_copies: number; excluded?: CopieExclue[] };
  instructions: Instructions | null;
  copies_to_add?: CopieCandidate[];
};
type Ouverture = Preparation & { revision: string };

function Blocages({ readiness }: { readiness: Preparation['readiness'] }) {
  if (!readiness.issues.length) return null;
  return <div className="notice caution" role="status"><div>
    <strong>{readiness.issues.length === 1 ? 'Point à régler' : 'Points à régler'}</strong>
    <ul>{readiness.issues.map(issue => <li key={issue}><a href={`#${readiness.issue_links[issue]}`}>{issue}</a></li>)}</ul>
  </div></div>;
}

export function PosteEnseignant({ assessmentId, copie, verification, file }: {
  assessmentId: number; copie?: string; verification?: string; file?: string;
}) {
  const endpoint = `/assessments/${assessmentId}/circuit`;
  const curriculum = `/evaluations/${assessmentId}`;
  const posteUrl = `/circuit/${assessmentId}/`;
  const preparation = useResource<Preparation>(endpoint);
  const depot = useAction();
  const ouverture = useAction();
  const ajout = useAction();
  const [courante, setCourante] = useState<Preparation>();
  const [apercu, setApercu] = useState<Ouverture>();
  const [accords, setAccords] = useState<string[]>([]);
  const [consignesModifiees, setConsignesModifiees] = useState(false);
  const etat = courante ?? preparation.data;
  useCibleReparation(Boolean(etat));
  const exclues = (apercu ?? etat)?.readiness.excluded ?? [];
  const poste = etat?.active && etat.url === posteUrl ? posteUrl : undefined;
  const copieValide = copie && /^[A-Za-z0-9_-]{1,16}$/.test(copie) ? copie : undefined;

  function actualiser() {
    setApercu(undefined);
    setAccords([]);
    setCourante(undefined);
    preparation.refresh();
  }

  if (!etat) return preparation.error ? <><Feedback error={preparation.error}/><button type="button" onClick={actualiser}>Réessayer</button></> : <Loading/>;
  if (poste && verification === 'lot') return <LotVerification assessmentId={assessmentId} poste={poste} file={file}/>;
  if (poste && copieValide && verification === 'directe') return <CircuitVerification assessmentId={assessmentId}
    copie={copieValide} poste={poste} file={file} directe/>;

  return <>
    <Section title={poste ? 'Poste enseignant' : 'Préparer le poste enseignant'} actions={
      poste ? <a className="button primary" href={poste}>Ouvrir le poste enseignant <ArrowRight size={16}/></a>
        : <Tag tone={etat.readiness.ready ? 'ready' : 'warn'}>{etat.readiness.ready ? 'Prêt pour l’ouverture' : 'Préparation en cours'}</Tag>
    }>
      <div className="form-stack">
        <p><strong>{etat.readiness.copies} {etat.readiness.copies === 1 ? 'copie prête' : 'copies prêtes'} sur {etat.readiness.total_copies}</strong></p>
        {poste && <p>Les références, les consignes et les scans des copies ouvertes sont figés.</p>}
        {!etat.active && <>
          <p>Préparez les références et les scans masqués avant l’ouverture. Le poste fige ce dossier pour la notation par le professeur.</p>
          <div className="row">
            <ButtonLink to={curriculum + '/documents'}>Documents et barème</ButtonLink>
            <ButtonLink to={curriculum + '/conditions'}>Conditions</ButtonLink>
            <ButtonLink to={curriculum + '/copies'}>Copies et masquage</ButtonLink>
          </div>
          <Blocages readiness={apercu?.readiness ?? etat.readiness}/>
          {exclues.length > 0 && <fieldset className="form-stack">
            <legend>Copies à traiter ({exclues.length})</legend>
            {apercu?.readiness.ready && <p>Confirmez chaque copie laissée en attente. Vous pourrez l’ajouter après avoir résolu le point signalé.</p>}
            <ul>{exclues.map(item => <li key={item.code}>
              {apercu?.readiness.ready ? <label className="check"><input type="checkbox" checked={accords.includes(item.code)} disabled={ouverture.loading}
                onChange={event => setAccords(event.target.checked ? [...accords, item.code] : accords.filter(code => code !== item.code))}/>
                Ouvrir sans {item.code}</label> : <strong>{item.code}</strong>}
              <p><a href={`#${item.repair_link}`}>{item.reason}</a></p>
            </li>)}</ul>
          </fieldset>}
          {apercu?.readiness.ready && <div className="notice caution" role="status"><div>
            <strong>Dossier prêt pour l’ouverture</strong>
            <p>Le poste utilisera les références, les consignes et les scans masqués présentés pour cette évaluation.</p>
          </div></div>}
          <div className="row">
            {!apercu?.readiness.ready && <button type="button" className="primary" disabled={ouverture.loading || depot.loading || consignesModifiees}
              onClick={() => void ouverture.run(async () => {
                const resultat = await api<Ouverture>(endpoint + '/preview', 'POST');
                setAccords([]);
                setApercu(resultat);
                setCourante(resultat);
              })}>Préparer l’ouverture</button>}
            {apercu?.readiness.ready && <button type="button" className="primary" disabled={ouverture.loading || depot.loading || consignesModifiees || accords.length !== exclues.length}
              onClick={() => {
                const revision = apercu.revision;
                setApercu(undefined);
                void ouverture.run(async () => {
                  try {
                    const resultat = await api<Preparation>(endpoint + '/confirm', 'POST', { revision, excluded: accords });
                    setCourante(resultat);
                    if (resultat.active && resultat.url === posteUrl) window.location.assign(posteUrl);
                  } catch (error) {
                    actualiser();
                    throw error;
                  }
                });
              }}>Confirmer l’ouverture</button>}
            {apercu && <button type="button" disabled={ouverture.loading || depot.loading} onClick={() => setApercu(undefined)}>Fermer l’aperçu</button>}
            {!apercu && <button type="button" disabled={ouverture.loading || depot.loading} onClick={actualiser}>Actualiser les contrôles</button>}
          </div>
        </>}
        {etat.active && !poste && <Feedback error="L’adresse du poste de cette évaluation est indisponible."/>}
        <Feedback error={ouverture.error || preparation.error}/>
      </div>
    </Section>
    {poste && copieValide && <CircuitVerification key={`${assessmentId}:${copieValide}`} assessmentId={assessmentId} copie={copieValide} poste={poste} file={file}/>}
    {poste && copie && !copieValide && <Feedback error="Le code de copie n’est pas valide."/>}
    {poste && !copie && <Section title="Copies à ajouter" actions={<button type="button" disabled={ajout.loading} onClick={actualiser}>Actualiser les contrôles</button>}>
      <div className="form-stack">
        {etat.copies_to_add?.length ? <ul>{etat.copies_to_add.map(item => <li key={item.submission_id} className="row">
          <strong>{item.code}</strong> <span>{item.reason ?? 'Prête à ajouter'}</span>
          {item.revision && <button type="button" disabled={ajout.loading} onClick={() => void ajout.run(async () => {
            try {
              setCourante(await api<Preparation>(endpoint + '/copies', 'POST', {submission_id: item.submission_id, revision: item.revision}));
            } catch (error) {
              actualiser();
              throw error;
            }
          }, `La copie ${item.code} est ajoutée au poste.`)}>Ajouter {item.code}</button>}
          {item.repair_link && <ButtonLink to={item.repair_link}>Préparer {item.code}</ButtonLink>}
        </li>)}</ul> : <p>Aucune copie à ajouter pour le moment.</p>}
        <div className="row"><ButtonLink to={curriculum + '/copies'}>Préparer les copies dans l’Atelier</ButtonLink></div>
        <Feedback {...ajout}/>
      </div>
    </Section>}
    {poste && !copie && <Section title="Vérification d’une copie">
      <p>Ouvrez une copie dans le poste enseignant et verrouillez la notation pour préparer sa vérification.</p>
    </Section>}
    {poste && <CircuitVerification assessmentId={assessmentId} poste={poste}/>}
    <ConsignesCircuit key={JSON.stringify(etat.instructions)} initiales={etat.instructions?.instructions ?? []}
      actif={etat.active} busy={depot.loading || ouverture.loading} modifier={setConsignesModifiees} erreur={depot.error} message={depot.message}
      sauvegarder={fichier => {
        setApercu(undefined);
        void depot.run(async () => {
          setCourante(await api<Preparation>(endpoint + '/instructions', 'PUT', fileForm(fichier)));
          setConsignesModifiees(false);
        }, 'Consignes enregistrées.');
      }}/>
  </>;
}
