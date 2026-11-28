import { ButtonLink, Heading, Section } from './ui.tsx';

export function CorrectionGuide() {
  return <>
    <Heading title="Guide de correction" subtitle="Suivez les étapes pour corriger les copies d’un groupe et remettre les résultats."/>
    <ol className="guide-steps">
      <li><Section title="Créer le groupe et l’évaluation">
        <div className="form-stack">
          <p>Dans <strong>Classes</strong>, ouvrez le groupe ou créez-le. Enregistrez la liste des élèves avant de créer l’évaluation afin de retrouver les bonnes inscriptions au moment d’attribuer les copies.</p>
          <p>Dans <strong>Nouvelle évaluation</strong>, renseignez le titre, le groupe, le profil, la date, la variante du sujet et la session. Si l’évaluation existe déjà, filtrez la liste des évaluations par groupe et ouvrez la bonne variante.</p>
          <div className="row">
            <ButtonLink to="/classes">Ouvrir les classes</ButtonLink>
            <ButtonLink to="/evaluations/nouvelle">Nouvelle évaluation</ButtonLink>
          </div>
        </div>
      </Section></li>
      <li><Section title="Préparer les références et le barème">
        <div className="form-stack">
          <p>Dans <strong>Documents</strong>, ajoutez le sujet, le corrigé et le barème. Relisez les textes extraits, puis renseignez les références utilisées pour corriger. Vérifiez les maxima, les crédits partiels et les variantes admises par question.</p>
          <p>Pour un fichier structuré, ouvrez <strong>Barème JSON structuré → Déposer un barème JSON</strong>, puis <strong>Préparer cette version</strong>. Associez les pièces utiles et complétez les références par question.</p>
          <p>Cliquez sur <strong>Contrôler la cohérence</strong> et arbitrez les écarts. Pour un barème JSON, cochez la confirmation de relecture et actualisez le contrôle. Terminez par <strong>Enregistrer les références et le barème</strong> ou <strong>Confirmer la nouvelle version</strong>, selon l’écran affiché.</p>
          <ButtonLink to="/evaluations">Ouvrir les évaluations</ButtonLink>
        </div>
      </Section></li>
      <li><Section title="Importer et attribuer les copies">
        <div className="form-stack">
          <p><strong>Copies déjà prêtes dans la Réception.</strong> Sélectionnez le lot et l’évaluation de destination. Examinez les PDF et choisissez l’élève retenu pour chaque copie. Cliquez sur <strong>Vérifier la sélection</strong>, <strong>Confirmer les affectations</strong> puis <strong>Importer la sélection confirmée</strong>.</p>
          <p><strong>Scans à importer directement.</strong> Ouvrez l’onglet <strong>Copies</strong> de l’évaluation. Ajoutez les scans, ordonnez les pages, choisissez l’élève et cliquez sur <strong>Assembler la copie</strong>. Si le PDF contient plusieurs élèves, utilisez <strong>Découper un PDF de classe</strong>.</p>
          <p>Contrôlez la variante, la pagination et la complétude. Signalez les absences ou les copies non remises. Si des aménagements s’appliquent, vérifiez dans <strong>Conditions</strong> les mesures pédagogiques et les critères concernés avant de corriger.</p>
          <ButtonLink to="/imports">Ouvrir la réception</ButtonLink>
        </div>
      </Section></li>
      <li><Section title="Relire les transcriptions">
        <div className="form-stack">
          <p>Dans <strong>Lecture</strong>, ouvrez une copie. Vous pouvez saisir les régions ou utiliser <strong>Lire la page localement</strong> pour obtenir un brouillon. Comparez chaque région à son image, rattachez-la à la question et conservez ce qui est effectivement écrit, y compris les erreurs de l’élève.</p>
          <p>Cliquez sur <strong>Valider la lecture</strong> pour chaque région vérifiée, puis enregistrez la copie. Signalez les passages illisibles ou incertains. Pour une lecture avec l’IA, vérifiez aussi le masquage des pages avant de les inclure dans un lot.</p>
          <details>
            <summary>Configurer l’assistance IA</summary>
            <p>Dans <strong>Paramètres → Connexions à l’IA → OpenAI Responses API</strong>, renseignez le projet et cliquez sur <strong>Protéger et enregistrer la clé</strong>. Dans <strong>Essais avec OpenAI Responses API</strong>, chargez les modèles accessibles, choisissez le modèle, puis cliquez sur <strong>Préparer l’aperçu de l’essai</strong>. Relisez l’aperçu avant de lancer l’essai fictif.</p>
            <p>Pour un barème JSON actif, utilisez aussi le périmètre <strong>Correction et seconde analyse avec barème JSON</strong>.</p>
            <p>Dans <strong>Assistance par lot</strong>, sélectionnez les copies et cliquez sur <strong>Estimer le lot</strong>. Vérifiez les opérations, la sélection, le modèle et le montant prévu avant de cliquer sur <strong>Lancer le lot</strong>.</p>
            <div className="row"><ButtonLink to="/parametres">Ouvrir les paramètres IA</ButtonLink></div>
          </details>
        </div>
      </Section></li>
      <li><Section title="Corriger et arbitrer les points">
        <div className="form-stack">
          <p>Dans <strong>Correction</strong>, examinez la transcription relue, la preuve et la règle du barème pour chaque critère. Si vous utilisez l’IA, choisissez l’opération <strong>Correction</strong> dans <strong>Assistance par lot</strong>, puis relisez ses propositions.</p>
          <p>Vérifiez les conditions du crédit partiel et les aménagements confirmés, indiquez la preuve et le motif, puis choisissez <strong>Enregistrer les points</strong>. Gardez les critères indécidables en attente et réservez le zéro aux tentatives évaluées à zéro ou aux absences de réponse vérifiées.</p>
        </div>
      </Section></li>
      <li><Section title="Rédiger les retours et valider">
        <div className="form-stack">
          <p>Dans chaque copie, ancrez les annotations sur les bonnes régions. Dans <strong>Validation</strong>, rédigez l’appréciation et le bilan à partir des points retenus, des preuves et d’une action utile pour l’élève.</p>
          <p>Pour utiliser les brouillons de l’IA, choisissez <strong>Annotations, appréciation et bilan</strong> dans <strong>Correction → Assistance par lot</strong>. Relisez et modifiez les propositions dans <strong>Retours pédagogiques de la copie</strong>, puis cliquez sur <strong>Enregistrer les textes retenus</strong>.</p>
          <p>Vérifiez les points, les textes et la complétude de la copie avant de cliquer sur <strong>Valider la copie</strong>. L’Atelier fige la version qui servira aux exports.</p>
        </div>
      </Section></li>
      <li><Section title="Exporter les résultats du groupe">
        <div className="form-stack">
          <p>Dans <strong>Validation</strong>, utilisez <strong>Préparer le PDF annoté</strong> pour une copie. Dans <strong>Exports</strong> de l’évaluation, vérifiez le nombre de copies validées, puis choisissez <strong>Relevé CSV</strong> ou <strong>Préparer les copies PDF (ZIP)</strong>.</p>
          <p>Ouvrez un PDF et vérifiez la concordance des points et des retours avec la version validée. Le <strong>Bilan de classe</strong> permet de consulter les résultats par question ou compétence et de préparer une reprise avec le groupe.</p>
        </div>
      </Section></li>
    </ol>
    <Section title="À propos"><p>Créé par cyranoaladin.</p></Section>
  </>;
}
