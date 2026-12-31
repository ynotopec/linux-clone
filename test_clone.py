import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
import subprocess as sp
import linux_clone as c


class Clone(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dst = Path(tmp.name) / 'dst'
        self.dst.mkdir()
        self.root = dict(name='/dev/sdb2', type='part', fstype='ext4', uuid='abcd-0001',
                         partuuid='abcd', parttype='', model=None, serial=None, mountpoints=[None], ro=False, size=2**34)
        self.esp = dict(self.root, name='/dev/sdb1', parttype=c.ESP, fstype='vfat',
                        uuid='1234-ABCD', partuuid='eeee')
        self.disk = dict(self.root, name='/dev/sdb', type='disk', uuid=None, partuuid=None,
                         children=[self.root, self.esp], model='test', serial='test')
        self.spec = c.select([self.disk], '/dev/sdb2')

    def test_inventory_labels(self):
        import io
        import json
        self.root.update(partlabel='OS', label='OS_test')
        with (patch.object(c, 'output', return_value=json.dumps({'blockdevices': [self.disk]})) as ls,
              patch('sys.argv', ['clone-os.sh', 'list']), patch('sys.stdout', new_callable=io.StringIO) as out):
            c.main()
        columns = ls.call_args.args[-1].split(',')
        self.assertIn('PARTLABEL', columns)
        self.assertIn('LABEL', columns)
        self.assertIn('[1] /dev/sdb2', out.getvalue())
        self.assertIn('PARTLABEL="OS" LABEL="OS_test"', out.getvalue())
        self.assertIn('PARTLABEL=— LABEL=—', out.getvalue())

    def add_luks(self):
        mapper = dict(self.root, type='crypt', name='/dev/mapper/data', uuid='cccc',
                      partuuid=None, **{'maj:min': '253:0'})
        sibling = dict(self.root, name='/dev/sdb5', fstype='crypto_LUKS', uuid='bbbb',
                       partuuid='ffff', children=[mapper])
        self.disk['children'].append(sibling)
        return sibling, mapper

    def test_uefi_data_mapper(self):
        sibling, mapper = self.add_luks()
        for path in (None, '/media/user/data'):
            mapper['mountpoints'] = [path]
            self.assertEqual(c.select([self.disk], self.root['name']), self.spec)
        with patch.object(c, 'holders', return_value={'253:0'}):
            c.check_holders(sibling, False)
        with patch.object(c, 'holders', return_value={'253:0', '253:1'}):
            with self.assertRaises(ValueError):
                c.check_holders(sibling, False)

    def test_mapper_limits(self):
        sibling, mapper = self.add_luks()
        for path in ('/', '/boot', '/boot/efi', '[SWAP]', '/usr', '/media-other'):
            mapper['mountpoints'] = [path]
            with self.assertRaises(ValueError):
                c.select([self.disk], self.root['name'])
        mapper['mountpoints'] = [None]
        self.esp.update(parttype=c.BIOS, fstype=None)
        with self.assertRaises(ValueError):
            c.select([self.disk], self.root['name'])

    def test_desktop_mounts(self):
        listing = (f'/ 259:2\n/share 259:6\n/scratch 259:7\n/home/.snap 8:46\n'
                   f'/var/cache/lxc/download 0:47\n/boot/efi 8:2')
        c.check_mounts(listing, '259:2')
        with self.assertRaises(ValueError):
            c.check_mounts('/share 259:2', '259:2')
        for path in ('/boot 259:3', '/usr 259:4', '/etc/bind 259:5', '/var/lib/docker 8:48'):
            with self.assertRaisesRegex(ValueError, 'non pris en charge'):
                c.check_mounts(path, '8:1')

    def test_rsync_handles_unlisted_data_mount(self):
        c.check_mounts('/data 259:6\n/archive 8:3', '259:5')
        for path in ('/data 259:5', '/var 8:4', '/usr/local 259:6', '/boot 259:5'):
            with self.assertRaises(ValueError):
                c.check_mounts(path, '259:5')

    def test_quiet_desktop(self):
        import io
        listing = ('/ 259:5\n/dev 0:1\n/proc 0:2\n/proc 0:2\n/sys/kernel 0:3\n'
                   '/run/media/user/data 8:5\n/snap/core/1 7:2\n/var/cache/lxc/download 0:4\n'
                   '/var/lib/upower 0:5\n/share 259:6\n/scratch 259:8')
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            c.check_mounts(listing, '259:5')
            c.check_mounts('/var/lib/upower 259:5', '259:5')
        self.assertEqual(out.getvalue(), '')

    def test_all_blockers(self):
        with self.assertRaises(ValueError) as error:
            c.check_mounts('/usr 259:4\n/usr 259:4\n/var/lib/upower-old 0:6\n/etc 259:5', '259:5')
        self.assertEqual(str(error.exception).count('/usr'), 1)
        for path in ('/var/lib/upower-old', '/etc'):
            self.assertIn(path, str(error.exception))

    def legacy(self):
        self.root.update(partlabel='OS', label='OS250925_abc')
        (self.dst / 'etc').mkdir()
        (self.dst / 'etc/fstab').write_text(c.fstab(self.root, self.esp))
        fat = self.dst.parent / 'efi'
        (fat / 'EFI/BOOT').mkdir(parents=True)
        (fat / 'old-2025-09').mkdir()
        return fat

    def test_legacy_proof(self):
        fat = self.legacy()
        with patch.object(c, 'mounted', return_value=nullcontext(fat)):
            self.assertEqual(c.inspect_target(self.dst, self.spec, fat), ('legacy', 'legacy'))
            (fat / 'EFI/Microsoft').mkdir()
            with self.assertRaisesRegex(ValueError, 'EFI/Microsoft'):
                c.inspect_target(self.dst, self.spec, fat)
        for field, value in [('partlabel', 'DATA'), ('label', 'OS250925_def'), ('label', 'OS251332_abc')]:
            self.assertFalse(c.legacy_label(dict(self.root, **{field: value})))
        for part in (self.root, self.esp):
            (self.dst / 'etc/fstab').write_text(c.fstab(self.root, self.esp).replace(part['uuid'], 'bad'))
            with self.assertRaisesRegex(ValueError, 'fstab'):
                c.inspect_target(self.dst, self.spec, fat)

    def test_plan_reports_esp_and_space(self):
        fat = self.legacy()
        (fat / 'EFI/vendor').mkdir()
        (fat / 'EFI/other').mkdir()
        def mount(device, path, options):
            self.assertTrue(options.startswith('ro'))
            return nullcontext(fat if device == self.esp['name'] else self.dst)
        with (patch.object(c, 'checked', return_value=self.spec), patch.object(c, 'mounted', side_effect=mount),
              patch.object(c, 'run') as command, patch.object(c, 'preview', side_effect=ValueError('Espace insuffisant')),
              self.assertRaises(ValueError) as err):
            c.execute('plan', self.root['name'], self.dst)
        for message in ('EFI/vendor', 'EFI/other', 'Espace insuffisant'):
            self.assertIn(message, str(err.exception))
        command.assert_called_once_with('e2fsck', '-fn', self.root['name'])
        for path in (fat, self.dst):
            self.assertFalse((path / c.MARK).exists())

    def test_legacy_update(self):
        fat = self.legacy()
        src = self.dst.parent / 'source'
        (src / 'etc').mkdir(parents=True)
        (src / 'etc/new').write_text('first')
        (self.dst / 'stale').touch()
        actions = []
        def command(*args):
            actions.append(args[0])
            if args[0] == 'rsync':
                sp.run(args, check=True, stdout=sp.DEVNULL)
            if args[0] == 'e2label':
                self.root['label'] = args[-1]
        def mount(device, *args):
            return nullcontext(fat if device == self.esp['name'] else self.dst)
        real_output = c.output
        def output(*args):
            return self.root['label'] if args[0] == 'e2label' else real_output(*args)
        args = c.sync_args(src, self.dst)
        with (patch.dict(os.environ, LC_ALL='C'), patch.object(c, 'checked', return_value=self.spec),
              patch.object(c, 'mounted', side_effect=mount), patch.object(c, 'sync_args', return_value=args),
              patch.object(c, 'run', side_effect=command), patch.object(c, 'output', side_effect=output),
              patch.object(c, 'configure'), patch.object(c, 'verify', side_effect=lambda *a: actions.append('verify')),
              patch('platform.machine', return_value='x86_64'), patch('shutil.which', return_value=True),
              patch.object(Path, 'glob', return_value=[True]), patch.object(Path, 'is_file', return_value=True),
              patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True),
              patch('builtins.input', side_effect=['', 'ADOPTER /dev/sdb2 d-0001', 'ACTUALISER /dev/sdb2 d-0001'])):
            c.execute('plan', '/dev/sdb2', self.dst)
            with self.assertRaisesRegex(ValueError, 'Annulé'):
                c.execute('run', '/dev/sdb2', self.dst)
            self.assertTrue((self.dst / 'stale').exists())
            for path in (fat, self.dst):
                self.assertFalse((path / c.MARK).exists())
            c.execute('run', '/dev/sdb2', self.dst)
            self.assertFalse((self.dst / 'stale').exists())
            self.assertEqual((self.dst / 'etc/new').read_text(), 'first')
            self.assertLess(actions.index('verify'), actions.index('e2label'))
            (src / 'etc/new').write_text('second')
            c.execute('run', '/dev/sdb2', self.dst)
            self.assertEqual((self.dst / 'etc/new').read_text(), 'second')
            for path in (fat, self.dst):
                self.assertEqual((path / c.MARK).read_text(), self.root['uuid'])

    def test_device(self):
        for name in ('/dev/sdb', '/dev/sdb1', 'sdb2', '/dev/sdb2 -o rw'):
            with self.assertRaises(ValueError):
                c.select([self.disk], name)

    def test_busy_sibling(self):
        for path in ('/', '/boot/efi', '[SWAP]'):
            self.esp['mountpoints'] = [path]
            with self.assertRaisesRegex(ValueError, 'protégé'):
                c.select([self.disk], self.root['name'])

    def test_duplicate_uuid(self):
        with self.assertRaisesRegex(ValueError, 'dupliqué'):
            c.select([self.disk, dict(self.root, name='/dev/sdc')], self.root['name'])

    def test_bios(self):
        self.esp.update(parttype=c.BIOS, fstype=None)
        spec = c.select([self.disk], self.root['name'])
        self.assertEqual(spec[2:], (None, True))
        self.assertNotIn('efi', c.fstab(self.root, None))

    def test_ownership(self):
        (self.dst / 'data').touch()
        with self.assertRaises(ValueError):
            c.owned(self.dst, 'id')
        c.reset(self.dst / c.MARK, 'id')
        c.owned(self.dst, 'id')
        with self.assertRaises(ValueError):
            c.owned(self.dst, 'another')

    def test_rsync(self):
        src = self.dst.parent / 'src'
        for path in ('etc/ssh/ssh_host_rsa_key', 'etc/fstab', 'home/a', 'root/b', 'etc/machine-id',
                     'var/lib/upower/state', 'usr/file'):
            (src / path).parent.mkdir(exist_ok=True, parents=True)
            (src / path).write_text('test')
        (self.dst / 'obsolete').touch()
        args = c.sync_args(src, self.dst)
        with patch.dict(os.environ, LC_ALL='C'):
            c.preview(args, self.dst)
        self.assertEqual(list(self.dst.iterdir()), [self.dst / 'obsolete'])
        c.run(*args)
        self.assertEqual([p.relative_to(self.dst).as_posix() for p in self.dst.rglob('*') if p.is_file()], ['usr/file'])
        self.assertTrue((src / 'etc/machine-id').exists())

    def test_verify_boot(self):
        spec = (self.disk, self.root, None, True)
        (self.dst / 'etc').mkdir()
        (self.dst / 'etc/fstab').write_text(c.fstab(self.root, None))
        (self.dst / 'boot/grub').mkdir(parents=True)
        (self.dst / 'boot/grub/grub.cfg').write_text('vmlinuz-test ' + self.root['uuid'])
        (self.dst / 'boot/vmlinuz-test').touch()
        with self.assertRaises(ValueError):
            c.verify(self.dst, spec)
        (self.dst / 'boot/initrd.img-test').touch()
        c.verify(self.dst, spec)

    def test_capacity(self):
        stats = 'Total transferred file size: 12 bytes\nNumber of created files: 1\nNumber of deleted files: 0'
        with patch.object(c, 'output', return_value=stats), patch('os.statvfs') as stat:
            stat.return_value.f_frsize = 4096
            stat.return_value.f_bavail = 10
            with self.assertRaisesRegex(ValueError, 'Espace'):
                c.preview(['rsync', 'source', 'cible'], self.dst)
            stat.return_value.f_bavail = 1000000
            stat.return_value.f_favail = 0
            with self.assertRaisesRegex(ValueError, 'Inodes'):
                c.preview(['rsync', 'source', 'cible'], self.dst)

    def test_cleanup_on_interrupt(self):
        with patch.object(c, 'run') as command, self.assertRaises(KeyboardInterrupt):
            with c.mounted('/dev', self.dst, 'bind'):
                raise KeyboardInterrupt
        command.assert_called_with('umount', str(self.dst))

    def test_run_guards(self):
        self.spec = (self.disk, self.root, None, False)
        for scenario in ('cancel', 'changed', 'failed'):
            calls = []
            def cmd(*args):
                calls.append(args[0])
                if args[0] == 'rsync':
                    raise sp.CalledProcessError(23, args)
            answer = '' if scenario == 'cancel' else 'CLONER /dev/sdb2 d-0001'
            with (patch.object(c, 'checked', side_effect=[self.spec, None if scenario == 'changed' else self.spec]),
                  patch.object(c, 'mounted', return_value=nullcontext(self.dst)),
                  patch.object(c, 'preview'), patch.object(c, 'run', side_effect=cmd),
                  patch.object(c, 'configure') as cfg, patch('platform.machine', return_value='x86_64'),
                  patch('shutil.which', return_value=True), patch.object(Path, 'glob', return_value=[True]),
                  patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True),
                  patch('builtins.input', return_value=answer),
                  self.assertRaises(sp.CalledProcessError if scenario == 'failed' else ValueError)):
                c.execute('run', '/dev/sdb2', self.dst)
            cfg.assert_not_called()
            self.assertEqual('rsync' in calls, scenario == 'failed')
            self.assertEqual((self.dst / c.MARK).exists(), scenario == 'failed')


if __name__ == '__main__':
    unittest.main()
