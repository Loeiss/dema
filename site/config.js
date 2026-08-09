/* Configuration publique optionnelle de l'interface.
   La connexion sécurisée lit maintenant son Client ID depuis /api/auth/config,
   afin qu'aucune configuration OAuth ne diverge entre le navigateur et le serveur. */
window.FLUXO_CONFIG = {
  GOOGLE_CLIENT_ID: "",

  // (plus tard, si tu ajoutes Facebook / Apple)
  FACEBOOK_APP_ID: "",
  APPLE_CLIENT_ID: ""
};
