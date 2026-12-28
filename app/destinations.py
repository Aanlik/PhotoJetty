"""Compare writable target trees across registered roots, including bind aliases."""
from pathlib import Path
import re

from .authorized_mounts import load_mounts
from .config import folder_key, task_folders


def _mount_path(value):
    return Path(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), value))


class Destinations:
    def __init__(self, state, volume):
        self.roots = {m['id']: (Path(m['container_path']), Path(m['host_path']))
                      for m in load_mounts(state)}
        root = getattr(volume, 'root', None)
        if root is not None:
            self.roots['default'] = (Path(root), Path(root))
        self.mounts = []
        mountinfo = Path('/proc/self/mountinfo')
        if mountinfo.exists():
            for line in mountinfo.read_text().splitlines():
                fields = line.split()
                self.mounts.append((_mount_path(fields[4]), fields[2], _mount_path(fields[3])))
            self.mounts.sort(key=lambda m: len(m[0].parts), reverse=True)

    def targets(self, task):
        rid = task.archive_root or 'default'
        for folder in task_folders(task):
            yield self.target(rid, folder)

    def target(self, rid, folder):
        names = {'root:' + rid: Path(folder_key(folder))}
        paths = self.roots.get(rid)
        label = f'{rid}/{folder}'
        if paths:
            local, host = paths
            actual = local.resolve() / folder  # target guards reject symlink children
            label = str(host / folder)
            names['host'] = Path(folder_key(label))
            names['local'] = Path(folder_key(str(actual)))
            for mount, dev, fs_root in self.mounts:
                if actual.is_relative_to(mount):
                    names['device:' + dev] = Path(folder_key(str(fs_root / actual.relative_to(mount))))
                    break
        return label, names

    def trial_guard(self, rid, tasks):
        # Unknown roots cannot be proven disjoint from a proposed deletion.
        tasks = tuple(tasks)
        if rid not in self.roots or any((t.archive_root or 'default') not in self.roots for t in tasks):
            return lambda name: True
        # A root-level task excludes its own reserved trial-* children. This
        # exemption does not apply to nested roots, aliases or split targets.
        protected = [self.target(t.archive_root or 'default', folder)[1]
                     for t in tasks for folder in task_folders(t)
                     if not (folder == '.' and (t.archive_root or 'default') == rid)]
        def blocked(name):
            _, candidate = self.target(rid, name)
            return any(self.intersects(candidate, peer) for peer in protected)
        return blocked

    @staticmethod
    def intersects(left, right):
        return any(left[k].is_relative_to(right[k]) or right[k].is_relative_to(left[k])
                   for k in left.keys() & right.keys())

    def overlap(self, task, peer):
        left, right = list(self.targets(task)), list(self.targets(peer))
        for label, names in left:
            for peer_label, peer_names in right:
                if self.intersects(names, peer_names):
                    return label, peer_label
        return None
