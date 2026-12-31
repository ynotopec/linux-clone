# linux-clone

Clone supervisé de la racine Linux courante vers une partition **dédiée et de confiance**. Version expérimentale : démarrage BIOS/UEFI non validé sur machine réelle. Le script historique est conservé dans Git au commit `5c086de` ; ne pas le lancer pour contourner un refus.

## Utilisation

```sh
./clone-os.sh list                  # inventaire, sans écriture
./clone-os.sh check /dev/sdb2       # topologie seulement
sudo ./clone-os.sh                  # assistant numéroté, simulation par défaut
sudo ./clone-os.sh plan /dev/sdb2   # contrôle ext4 et rsync à blanc
sudo ./clone-os.sh run /dev/sdb2    # refait le plan, exige une confirmation écrite
sudo ./clone-os.sh verify /dev/sdb2 # contrôle statique hors ligne
```

Remplacer `/dev/sdb2` par la partition racine de destination, jamais le disque. Les numéros indiquent des candidats, pas une validation. `plan` et `verify` montent en lecture seule dans un espace privé ; `plan` peut être long. Le bilan rsync exclut les écritures ultérieures de GRUB et de l’initramfs. Marge minimale : 1 Gio et 1 024 inodes. Le contrôle ne garantit pas la place finale.

## Conditions

- Debian/Ubuntu x86-64, Python système ≥ 3.12, Bash, util-linux, e2fsprogs, rsync, coreutils, openssh-client, initramfs-tools et modules GRUB adaptés (`grub-pc-bin`, `grub-efi-amd64-bin`). Exécuter sur l’hôte, sans conteneur ni automontage concurrent.
- Source `/` ext4 ou XFS sur partition directe. Pas de `/boot` séparé (sauf ESP), LVM, RAID, chiffrement actif ou sous-volumes Btrfs. Les volumes de données distincts sont laissés à `rsync -x` : leur contenu ne fait pas partie du clone. Les montages système critiques (notamment `/boot`, `/usr`, `/etc`, `/var`, `/var/lib`) et les montages liés au même système de fichiers restent bloquants hors exclusions explicites. Arrêter les services en écriture et démonter leurs volumes avant le lancement : **copie à chaud sans snapshot**, pas de garantie de cohérence transactionnelle.
- `/share` et `/scratch` sur des systèmes de fichiers distincts de `/` sont ignorés par `rsync -x`, sans reprise dans le fstab. Un bind de la racine à ces emplacements reste refusé. Les montages ignorés ne produisent pas de journal ligne par ligne. Tous les chemins bloquants sont regroupés. Le contenu de `/var/lib/upower/` est exclu de la copie et des suppressions rsync, même sans montage distinct.
- En UEFI seul, une autre partition LUKS peut rester ouverte avec un unique mapping `crypt` sans descendant, non monté ou monté sous `/media/`, `/mnt/` ou `/run/media/`. Le programme ne le ferme pas. En présence de BIOS Boot, le disque entier doit être inactif. Les entrées actives de `/etc/crypttab` restent incompatibles avec `run`.
- Autre disque GPT inactif (sauf exception ci-dessus), racine ext4 déjà formatée, ESP FAT et/ou partition BIOS Boot dédiée (≥ 1 Mio). **Aucun partitionnement ni formatage.** Racine et ESP vides au premier usage, puis marqueur `.linux-clone-id` associé à l’UUID racine. Un ancien clone Bash non marqué peut être repris sous les conditions ci-dessous. Ne jamais fabriquer de marqueur. L’ESP ne doit pas être partagée. Secure Boot non pris en charge.

## Actualiser un clone sans reformater

Sur la branche `python`, commencer par `sudo ./clone-os.sh plan /dev/sdb2` (adapter la partition). Le plan ne crée aucun marqueur. Si la racine est reconnue mais que la disposition de l’ESP est inattendue, `plan` liste les entrées concernées et poursuit la simulation pour vérifier aussi la place disponible. `run` refuse toujours la reprise dans ce cas. `sudo ./clone-os.sh run /dev/sdb2` refait ces contrôles puis demande une phrase exacte :

- `ADOPTER` pour reprendre un clone Bash non vide : `PARTLABEL=OS`, label `OSyymmdd_xxx` avec date valide et début de l’UUID, `etc/fstab` du clone identifiant sa racine et, si présente, sa propre ESP par UUID ou PARTUUID. Pas de `/boot` séparé. Sur une ESP non marquée, seuls `EFI/BOOT` et les répertoires historiques `old-YYYY-MM` sont admis. Sauvegarder la cible et vérifier qu’elle est bien dédiée : ces indices ne prouvent pas la provenance du clone.
- `ACTUALISER` pour une cible déjà marquée. Les marqueurs lient les volumes à la racine, pas au succès de la dernière copie. Après un échec, vérifier le plan avant de réessayer.
- `CLONER` pour une nouvelle racine vide.

La reprise est un **miroir avec suppressions**, pas une fusion ni une sauvegarde versionnée. Les fichiers exclus restent exclus. UUID, PARTUUID et PARTLABEL sont conservés. Si le label respecte la convention historique OS, seule sa date est actualisée après vérification et démontage. `verify` attend le format géré par Python après la première reprise. Ne pas utiliser les commandes de cette section sur `main`.

## Effets de `run`

Après confirmation, rsync copie avec ACL, attributs et liens physiques et **supprime les fichiers surnuméraires non exclus**. Pas de copie des contenus de `/home`, `/root`, des répertoires temporaires ou des profils NetworkManager (liste complète : `EXCLUDE` dans `linux_clone.py`). Les exclusions peuvent conserver des données déjà présentes sur la cible. Les comptes, mots de passe système, nom d’hôte et autres secrets applicatifs peuvent être copiés. Prévoir la configuration des comptes et du réseau avant utilisation.

`fstab` est remplacé par la racine et, si présente, l’ESP par UUID ; aucun swap ou montage additionnel repris. Identifiant machine réinitialisé pour le prochain démarrage, clés hôte SSH régénérées. Reconstruction des initramfs et de GRUB en chroot : BIOS écrit sur le disque parent si BIOS Boot existe, UEFI remplace le chemin amovible sans modifier la NVRAM. Aucun téléchargement ni nettoyage intentionnel de la source. Le chroot n’est pas une sandbox : le contenu de la cible et les hooks système doivent être fiables.

**Sauvegarder le disque cible avant usage.** Pas de rollback. Sur échec ou interruption, le programme tente le démontage, renvoie un code non nul et peut laisser une copie partielle. Vérifier les montages et relancer `plan` avant une nouvelle tentative. `verify` contrôle fstab, références GRUB, présence du noyau, de l’initramfs et du fichier EFI le cas échéant ; il ne valide ni le code BIOS ni le démarrage. Tester sur disque jetable, source déconnectée, avant de compter sur le clone.

## Tests sans privilèges

```sh
shellcheck clone-os.sh
/usr/bin/python3 -B -m unittest -bv
```

Copie rsync réelle en répertoires temporaires ; périphériques, montages et erreurs simulés dans les tests unitaires. Aucun test de démarrage automatisé.
