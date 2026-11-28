function contraste(a, b) {
  function luminance(couleur) {
    const [r, g, b] = couleur.match(/[\d.]+/g).slice(0, 3).map(Number).map(valeur => {
      const canal = valeur / 255;
      return canal <= 0.04045 ? canal / 12.92 : ((canal + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  }
  const [sombre, clair] = [luminance(a), luminance(b)].sort((gauche, droite) => gauche - droite);
  return (clair + 0.05) / (sombre + 0.05);
}

module.exports = { contraste };
