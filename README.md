# linux-clone

- **`main`** : `clone-os.sh`, script Bash historique de clonage Linux par rsync et réinstallation de GRUB en chroot, identique au commit `c955643`.
- **[python](https://github.com/ynotopec/linux-clone/tree/python)** : réécriture Python avec sélection de la cible, simulation, contrôles et tests. Pour y passer : `git switch python`.

## Attention avant utilisation du script historique

Le script Bash ne propose **ni simulation ni validation du disque source**. Il modifie aussi le système hôte, utilise `rsync --delete`, écrase les 440 premiers octets du disque déduit et remplace les chargeurs de démarrage. Il contient également un téléchargement exécuté par `bash` sans vérification. Examiner le script avant utilisation et travailler sur des disques de test sauvegardés.

Les commandes `list`, `check`, `plan`, `run` et `verify` sont propres à la branche `python`. **Sur `main`, ces arguments sont ignorés et ne protègent pas contre un clonage réel.** Pour vérifier uniquement la syntaxe : `bash -n clone-os.sh`.
