import { useState } from 'react';

export function useStudioLayout() {
  const [largeurs, setLargeurs] = useState({ scan: 50, rubric: 56 });
  return {
    largeurs,
    redimensionner: (panneau: keyof typeof largeurs, valeur: number) => {
      setLargeurs(precedentes => ({ ...precedentes, [panneau]: valeur }));
    },
    colonnesLecture: { gridTemplateColumns: `minmax(15rem, ${largeurs.scan}fr) minmax(17rem, ${100 - largeurs.scan}fr)` },
    colonnesCorrection: { gridTemplateColumns: `minmax(10rem, ${100 - largeurs.rubric}fr) minmax(14rem, ${largeurs.rubric}fr)` },
  };
}
