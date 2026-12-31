"""Clonage supervisé Debian/Ubuntu, sans dépendance Python externe."""
import argparse
from datetime import date, datetime
import json
import os
import platform
import re
import shutil
import signal
import subprocess as sp
import sys
import tempfile
from contextlib import contextmanager, ExitStack
from pathlib import Path

ESP = 'c12a7328-f81f-11d2-ba4b-00a0c93ec93b'
BIOS = '21686148-6449-6e6f-744e-656564454649'
MARK = '.linux-clone-id'
EXCLUDE = ('dev/* proc/* sys/* run/* tmp/* var/tmp/* mnt/* media/* home/* root/* '
           'boot/efi/* boot/grub/* boot/initrd.img-* etc/fstab etc/machine-id '
           'var/lib/dbus/machine-id etc/ssh/ssh_host_* etc/NetworkManager/system-connections/* '
           'var/log/journal/* var/lib/initramfs-tools/* var/lib/upower/* overlay/* '
           'opt/teamviewer*/config/global.conf lost+found swapfile swap.img ' + MARK).split()


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def output(*args):
    return sp.check_output(args, text=True).strip()


def run(*args):
    sp.run(args, check=True)


def inventory():
    return json.loads(output('lsblk', '-Jbp', '-e', '7', '-o',
        'NAME,TYPE,SIZE,FSTYPE,PARTLABEL,LABEL,UUID,PARTTYPE,PARTUUID,MODEL,SERIAL,RO,MOUNTPOINTS,MAJ:MIN'))['blockdevices']


def flatten(nodes):
    for node in nodes:
        yield node
        yield from flatten(node.get('children', []))


def data_mapper(part, bios):
    children = part.get('children', [])
    if (bios or part['type'] != 'part' or part['fstype'] != 'crypto_LUKS'
            or len(children) != 1 or children[0]['type'] != 'crypt' or children[0].get('children')):
        return None
    mapper = children[0]
    if any(p and not p.startswith(('/media/', '/mnt/', '/run/media/')) for p in mapper['mountpoints']):
        return None
    return mapper


def holders(node):
    directory = Path('/sys/dev/block') / node['maj:min'] / 'holders'
    return {(entry / 'dev').read_text().strip() for entry in directory.iterdir()}


def check_holders(node, bios):
    mapper = data_mapper(node, bios)
    expected = {mapper['maj:min']} if mapper else set()
    require(holders(node) == expected, f"Utilisation inattendue : {node['name']}")


def select(tree, name):
    pairs = [(d, p) for d in tree for p in d.get('children', []) if p['name'] == name]
    require(len(pairs) == 1, 'Sélectionner une partition physique directe /dev/…')
    disk, root = pairs[0]
    require(disk['type'] == 'disk' and root['type'] == 'part' and root['fstype'] == 'ext4',
            'Destination : partition ext4 sur disque physique uniquement')
    parts = disk['children']
    efi = [p for p in parts if (p['parttype'] or '').lower() == ESP]
    bios = [p for p in parts if (p['parttype'] or '').lower() == BIOS]
    for n in [disk, *parts]:
        require(not n['ro'] and not any(n['mountpoints']) and n['type'] in ('disk', 'part'),
                f"Disque protégé : {n['name']} monté, actif, complexe ou en lecture seule")
        if n is not disk and n.get('children'):
            require(data_mapper(n, bios) and n not in efi + bios,
                    f"Disque protégé : {n['name']} → {n['children'][0]['name']} actif "
                    + ('(GRUB BIOS écrit sur le disque entier)' if bios else '(usage non isolé)'))
    require(len(efi) <= 1 and len(bios) <= 1 and (efi or bios), 'GPT : ESP ou BIOS Boot requise')
    require(root not in efi + bios, 'Partition de démarrage réservée')
    if bios:
        require(not bios[0]['fstype'] and bios[0]['size'] >= 1048576, 'BIOS Boot invalide')
    if efi:
        require(efi[0]['fstype'] == 'vfat', 'ESP non FAT')
    for p in [root] + efi:
        for key in ('uuid', 'partuuid'):
            val = p[key]
            require(re.fullmatch('[a-fA-F0-9-]+', val or '') and
                    sum(n[key] == val for n in flatten(tree)) == 1, f'{key} absent ou dupliqué')
    return disk, root, efi[0] if efi else None, bool(bios)


def checked(name):
    spec = select(inventory(), name)
    disk, root, esp, bios = spec
    host_mounts = set()
    if os.geteuid() == 0:
        host_mounts = {line.split()[2] for line in Path('/proc/1/mountinfo').read_text().splitlines()}
    for n in flatten([disk]):
        if n['type'] != 'crypt':  # select() already restricted crypt to isolated UEFI siblings
            require(n['maj:min'] not in host_mounts, f"{n['name']} monté sur l’hôte")
        dev = Path(n['name'])
        require(dev.is_block_device(), f'Périphérique absent : {dev}')
        num = dev.stat().st_rdev
        check_holders(n, bios)
        require(f'{os.major(num)}:{os.minor(num)}' == n['maj:min'],
                f'Périphérique changé ou utilisé : {dev}')
    source = output('findmnt', '-n', '-o', 'MAJ:MIN', '/')
    require(any(n['maj:min'] == source and n['type'] == 'part' and '/' in n['mountpoints']
                for n in flatten(inventory())), 'Source physique directe non identifiée')
    require(all(n['maj:min'] != source for n in flatten([disk])), 'Disque source interdit')
    require(output('findmnt', '-n', '-o', 'FSTYPE', '/') in ('ext4', 'xfs'),
            'Racine source non prise en charge (ext4 ou XFS requis)')
    check_mounts(output('findmnt', '-rn', '-o', 'TARGET,MAJ:MIN'), source)
    return spec


# Only trust a same-device bind if its contents are explicitly excluded:
# rsync -x alone does not stop at these mount points.
SKIPPED = tuple('/' + item[:-2] for item in EXCLUDE if item.endswith('/*') and '*' not in item[:-2])
SYSTEM = ('/boot', '/usr', '/etc', '/bin', '/sbin', '/lib', '/lib32', '/lib64', '/libx32', '/opt', '/var/lib', '/var/spool')


def check_mounts(listing, source):
    blocked = set()
    for row in listing.splitlines():
        path, device = row.rsplit(None, 1)
        if path == '/' or any(path == p or path.startswith(p + '/') for p in SKIPPED):
            continue
        if device == source or path == '/var' or any(
                path == p or path.startswith(p + '/') for p in SYSTEM):
            blocked.add(path)
    if blocked:
        raise ValueError('Montages source non pris en charge : ' + ', '.join(sorted(blocked)))


@contextmanager
def mounted(device, path, options):
    require(path.parent.resolve() == path.parent, 'Parent de montage ambigu')
    path.mkdir(exist_ok=True)
    require(path.resolve() == path and not path.is_mount(), f'Montage ambigu : {path}')
    run('mount', '-i', '-o', options, device, str(path))
    try:
        if options != 'bind':
            require(path.stat().st_dev == os.stat(device).st_rdev, 'Mauvais montage')
        yield path
    finally:
        run('umount', str(path))


def sync_args(src, dst):
    return ['rsync', '-aHAXx', '--numeric-ids', '--delete-delay',
            *('--exclude=/' + item for item in EXCLUDE), str(src).rstrip('/') + '/', str(dst) + '/']


def preview(args, dst):
    stats = output(*args[:-2], '--dry-run', '--stats', '--no-human-readable', *args[-2:])
    def field(key):
        return int(re.search('^' + key + r': (\d+)', stats, re.M)[1])
    size = field('Total transferred file size')
    count = field('Number of created files')
    free = os.statvfs(dst)
    print(f"Transfert : {size / 2**30:.2f} Gio | créations : {count} | suppressions : "
          f"{field('Number of deleted files')} | libre : {free.f_bavail * free.f_frsize / 2**30:.2f} Gio")
    require(free.f_bavail * free.f_frsize >= size + 2**30, 'Espace insuffisant (marge 1 Gio)')
    require(free.f_favail >= count + 1024, 'Inodes insuffisants')


def fstab(root, esp):
    text = f"UUID={root['uuid']} / ext4 defaults 0 1\n"
    if esp:
        text += f"UUID={esp['uuid']} /boot/efi vfat umask=0077 0 2\n"
    return text


def reset(path, text):
    path.unlink(missing_ok=True)
    with path.open('x') as stream:
        stream.write(text)


def configure(dst, spec):
    disk, root, esp, bios = spec
    for rel in ('etc', 'boot', 'var', 'var/lib', 'etc/ssh', 'var/lib/dbus',
                'etc/initramfs-tools', 'etc/initramfs-tools/conf.d', 'etc/default',
                'etc/default/grub.d', 'home', 'root'):
        p = dst / rel
        require(not p.is_symlink(), f'Lien inattendu : {p}')
        p.mkdir(exist_ok=True)
    (dst / 'root').chmod(0o700)
    for old in (dst / 'boot').glob('initrd.img-*'):
        old.unlink()
    reset(dst / 'etc/fstab', fstab(root, esp))
    reset(dst / 'etc/machine-id', '')
    dbus = dst / 'var/lib/dbus/machine-id'
    dbus.unlink(missing_ok=True)
    dbus.symlink_to('/etc/machine-id')
    for key in (dst / 'etc/ssh').glob('ssh_host_*'):
        key.unlink()
    reset(dst / 'etc/initramfs-tools/conf.d/resume', 'RESUME=none\n')
    reset(dst / 'etc/default/grub.d/99-linux-clone.cfg', 'GRUB_DISABLE_OS_PROBER=true\n')
    with ExitStack() as stack:
        if esp:
            stack.enter_context(mounted(esp['name'], dst / 'boot/efi', 'rw,umask=0077'))
        for d in ('dev', 'proc', 'sys'):
            stack.enter_context(mounted('/' + d, dst / d, 'bind'))
        def inside(*cmd):
            run('chroot', str(dst), *cmd)
        inside('ssh-keygen', '-A')
        inside('update-initramfs', '-c', '-k', 'all')
        if bios:
            inside('grub-install', '--target=i386-pc', '--recheck', disk['name'])
        if esp:
            inside('grub-install', '--target=x86_64-efi', '--efi-directory=/boot/efi',
                   '--no-nvram', '--removable', '--recheck')
        inside('update-grub')
        inside('grub-script-check', '/boot/grub/grub.cfg')


def verify(dst, spec):
    _, root, esp, _ = spec
    for rel in ('etc', 'etc/fstab', 'boot', 'boot/grub', 'boot/grub/grub.cfg'):
        require(not (dst / rel).is_symlink(), 'Lien inattendu : ' + rel)
    require((dst / 'etc/fstab').read_text() == fstab(root, esp), 'fstab inattendu')
    cfg = (dst / 'boot/grub/grub.cfg').read_text()
    require(root['uuid'] in cfg and any(k.is_file() and k.name in cfg and
            (k.parent / k.name.replace('vmlinuz-', 'initrd.img-')).is_file()
            for k in (dst / 'boot').glob('vmlinuz-*')), 'GRUB, noyau ou initramfs absent')
    if esp:
        with mounted(esp['name'], dst / 'boot/efi', 'ro') as fat:
            require((fat / 'EFI/BOOT/BOOTX64.EFI').is_file(), 'Chargeur EFI absent')


def legacy_label(root):
    match = re.fullmatch(r'OS([0-9]{6})_([0-9a-f]{3})', root.get('label') or '')
    if not match or root.get('partlabel') != 'OS' or match[2] != root['uuid'][:3]:
        return False
    try:
        datetime.strptime(match[1], '%y%m%d')
    except ValueError:
        return False
    return True


def legacy_fstab(dst, root, esp):
    table = dst / 'etc/fstab'
    require(table.resolve() == table and table.is_file() and table.stat().st_size < 1048576,
            'fstab du clone absent ou ambigu')
    rows = [line.partition('#')[0].split() for line in table.read_text().splitlines()]
    for path, part in [('/', root), ('/boot/efi', esp)]:
        if not part:
            continue
        refs = [row[0].strip('"') for row in rows if len(row) >= 3 and row[1] == path]
        allowed = {f"UUID={part['uuid']}", f"PARTUUID={part['partuuid']}",
                   f"/dev/disk/by-uuid/{part['uuid']}", f"/dev/disk/by-partuuid/{part['partuuid']}"}
        require(len(refs) == 1 and refs[0] in allowed,
                f'Ancien clone : fstab doit identifier {path} par son UUID ou PARTUUID cible')
    require(not any(len(row) > 1 and row[1] == '/boot' for row in rows),
            'Ancien clone avec /boot séparé non pris en charge')


def legacy_esp(fat):
    # The Bash script archived EFI/BOOT under old-YYYY-MM before reinstalling GRUB.
    unexpected = []
    for entry in fat.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            unexpected.append(entry.name)
        elif entry.name.upper() == 'EFI':
            unexpected.extend(str(p.relative_to(fat)) for p in entry.iterdir()
                              if p.name.upper() != 'BOOT' or p.is_symlink() or not p.is_dir())
        elif not re.fullmatch(r'old-[0-9]{4}-[0-9]{2}', entry.name):
            unexpected.append(entry.name)
    if unexpected:
        raise ValueError('ESP : entrées non reconnues : ' + ', '.join(map(repr, sorted(unexpected)))
                         + ' ; démarrage partagé possible, reprise bloquée')


def owned(dst, uid, legacy_check=None):
    marker = dst / MARK
    if marker.exists() or marker.is_symlink():
        require(not marker.is_symlink() and marker.is_file() and marker.read_text() == uid,
                'Marqueur de destination invalide')
        return 'managed'
    if all(p.name == 'lost+found' and p.is_dir() and not p.is_symlink() for p in dst.iterdir()):
        return 'empty'
    require(legacy_check is not None, 'Destination non vide et non gérée par linux-clone')
    legacy_check(dst)
    return 'legacy'


def inspect_target(dst, spec, esp_path, issues=None):
    _, root, esp, _ = spec
    uid = root['uuid']
    def validate(path):
        legacy_fstab(path, root, esp)
    state = owned(dst, uid, validate if legacy_label(root) else None)
    esp_state = None
    if esp:
        with mounted(esp['name'], esp_path, 'ro') as fat:
            try:
                esp_state = owned(fat, uid, legacy_esp if state == 'legacy' else None)
                require(shutil.disk_usage(fat).free >= 32 * 2**20, 'ESP trop pleine')
            except ValueError as exc:
                if issues is None:
                    raise
                issues.append(str(exc))
    return state, esp_state


def execute(mode, name, dst):
    spec = checked(name)
    disk, root, esp, bios = spec
    print(f"Source : / → {name} ({root['size']/2**30:.1f} Gio) | disque : {disk['name']} "
          f"{disk['model']!r} série {serial(disk)!r}\n{labels(root)} | UUID : {root['uuid']} | "
          f"ESP : {esp['name'] if esp else 'non'} | BIOS : {bios}")
    if mode == 'check':
        print('Topologie compatible. Espace et contenu à contrôler avec plan.')
        return
    print('Contrôle ext4 en lecture seule…', flush=True)
    try:
        run('e2fsck', '-fn', name)
    except sp.CalledProcessError as exc:
        if exc.returncode == 4:
            raise ValueError(f'{name} : erreurs ext4 non corrigées ou journal à rejouer. '
                             'Vérifier hors montage après sauvegarde ; aucune réparation automatique') from exc
        raise
    args = sync_args('/', dst)
    with mounted(name, dst, 'ro,noload,nodev,nosuid,noexec'):
        if mode == 'verify':
            owned(dst, root['uuid'])
            verify(dst, spec)
            print('Contrôles statiques réussis. Démarrage non testé.')
            return
        issues = [] if mode == 'plan' else None
        states = inspect_target(dst, spec, dst.parent / 'esp', issues)
        state = states[0]
        print({'legacy': 'Reprise d’un ancien clone Bash : fstab et amorçage seront remplacés.',
               'managed': 'Mise à jour du clone existant.', 'empty': 'Nouveau clone.'}[state])
        new_label = date.today().strftime('OS%y%m%d_') + root['uuid'][:3] if legacy_label(root) else None
        if new_label:
            print('LABEL après vérification : ' + new_label)
        print('Simulation rsync…' if mode == 'plan' else '[1/4] Simulation rsync…', flush=True)
        try:
            preview(args, dst)
        except ValueError as exc:
            if issues is None:
                raise
            issues.append(str(exc))
        if issues:
            raise ValueError('Plan bloqué :\n- ' + '\n- '.join(issues))
    if mode == 'plan':
        return
    require(platform.machine() == 'x86_64', 'Installation GRUB réservée à x86_64')
    require(any(Path('/boot').glob('vmlinuz-*')), 'Aucun noyau dans /boot')
    require(not Path('/etc/crypttab').exists() or not any(
        line.strip() and not line.lstrip().startswith('#')
        for line in Path('/etc/crypttab').read_text().splitlines()), 'crypttab actif non pris en charge')
    for tool in ('ssh-keygen', 'grub-install', 'grub-script-check', 'update-grub', 'update-initramfs', 'chroot'):
        require(shutil.which(tool), 'Outil manquant : ' + tool)
    for target, enabled in [('x86_64-efi', esp), ('i386-pc', bios)]:
        require(not enabled or Path('/usr/lib/grub', target, 'modinfo.sh').is_file(),
                'Modules GRUB absents : ' + target)
    require(sys.stdin.isatty() and sys.stdout.isatty(), 'Terminal interactif requis')
    print('ATTENTION : suppressions sur la cible et remplacement du démarrage.\n'
          'Copie à chaud non atomique : arrêter les services en écriture. /home et /root exclus.\n'
          'Utiliser uniquement des volumes de confiance. Entrée pour annuler.')
    if new_label:
        require(shutil.which('e2label'), 'Outil manquant : e2label')
    verb = {'legacy': 'ADOPTER', 'managed': 'ACTUALISER', 'empty': 'CLONER'}[state]
    phrase = f"{verb} {name} {root['uuid'][-6:]}"
    require(input(f'Confirmer par « {phrase} » : ') == phrase, 'Annulé')
    require(checked(name) == spec, 'Inventaire modifié, relancer')
    with mounted(name, dst, 'rw'):
        require(inspect_target(dst, spec, dst.parent / 'esp') == states, 'Cible modifiée depuis le plan')
        if esp and states[1] != 'managed':
            with mounted(esp['name'], dst.parent / 'esp', 'rw,umask=0077') as fat:
                require(owned(fat, root['uuid'], legacy_esp if state == 'legacy' else None) == states[1],
                        'ESP modifiée depuis le plan')
                reset(fat / MARK, root['uuid'])
        if state != 'managed':
            reset(dst / MARK, root['uuid'])
        print('[2/4] Copie…', flush=True)
        run(*args[:-2], '--info=progress2', *args[-2:])
        print('[3/4] Identité, fstab, initramfs et GRUB…', flush=True)
        configure(dst, spec)
        print('[4/4] Vérification…', flush=True)
        verify(dst, spec)
        run('sync', '-f', str(dst))
    if new_label and new_label != root['label']:
        require(checked(name) == spec, 'Cible modifiée, étiquette non actualisée')
        run('e2label', name, new_label)
        require(output('e2label', name) == new_label, 'Étiquette non confirmée')
    print('Copie terminée, cible démontée. Démarrage non testé.')


def labels(node):
    def display(key):
        value = node.get(key)
        return json.dumps(value, ensure_ascii=False) if value else '—'
    return f"PARTLABEL={display('partlabel')} LABEL={display('label')}"


def serial(n):
    value = n['serial'] or ''
    return value if len(value) <= 22 else value[:10] + '…' + value[-8:]


def mount_summary(n):
    paths = sorted(filter(None, n['mountpoints']), key=len)
    if not paths:
        return 'non monté'
    return repr(paths[0]) + (f' (+{len(paths)-1})' if len(paths) > 1 else '')


def main():
    os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', nargs='?', choices=['list', 'check', 'plan', 'run', 'verify'])
    parser.add_argument('partition', nargs='?', help='/dev/sdXY ou /dev/nvme…pN')
    opt = parser.parse_args()
    mode, name = opt.mode, opt.partition
    if mode in (None, 'list'):
        tree = inventory()
        choices = []
        for n in flatten(tree):
            if n['type'] not in ('disk', 'part', 'crypt'):
                continue
            reason = ''
            try:
                select(tree, n['name'])
                choices.append(n['name'])
                label = f'[{len(choices)}]'
            except ValueError as exc:
                label = ' — '
                if n['type'] == 'part' and n['fstype'] == 'ext4':
                    reason = f' · {exc}'
            info = f"{n['model'] or '-'!r} {serial(n)!r}" if n['type'] == 'disk' else labels(n)
            print(f"{label} {n['name']:20} {n['size']/2**30:8.1f} Gio {n['fstype'] or '-':6} "
                  f"{info} {mount_summary(n)}{reason}")
        if mode or not choices or not sys.stdin.isatty():
            if not choices:
                print('Aucune partition candidate. Voir les motifs sur les lignes ext4.')
            return
        index = input('Destination (numéro, Entrée = quitter) : ')
        if not index:
            return
        require(index.isdecimal() and 1 <= int(index) <= len(choices), 'Numéro invalide')
        name = choices[int(index)-1]
        mode = input('Action [plan] / check / run / verify : ') or 'plan'
        require(mode in ('check', 'plan', 'run', 'verify'), 'Action inconnue')
    require(name, 'Partition requise')
    if mode == 'check':
        execute(mode, name, None)
        return
    require(os.geteuid() == 0, 'Relancer avec sudo')
    require(os.path.samefile('/proc/self/ns/mnt', '/proc/1/ns/mnt'), 'Lancer depuis l’espace de montage de l’hôte')
    require(hasattr(os, 'unshare'), 'Python 3.12+ requis pour isoler les montages')
    os.unshare(os.CLONE_NEWNS)
    run('mount', '--make-rprivate', '/')
    # Never recursively delete a mountpoint, even after an unsuccessful umount.
    work = Path(tempfile.mkdtemp(prefix='linux-clone-', dir='/run'))
    try:
        execute(mode, name, work / 'root')
    finally:
        for p in [work / 'esp', work / 'root', work]:
            if p.exists():
                p.rmdir()


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        main()
    except (ValueError, OSError, sp.CalledProcessError, EOFError, KeyboardInterrupt) as exc:
        sys.exit(f'Arrêt : {exc or "interruption"}.')
