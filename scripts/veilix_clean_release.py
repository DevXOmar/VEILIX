"""Make a verified clean BankBench publication without changing the source repo."""
import hashlib
import json
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path

import pyarrow.parquet as pq
import yaml
from huggingface_hub import HfApi, CommitOperationAdd, get_token, hf_hub_download, snapshot_download
from huggingface_hub.errors import RepositoryNotFoundError

SOURCE = 'XOmar/VEILIX-BankBench'
REVISION = '7a5350a495d6a91cb271cce6e8c903ab5b0bca25'
TARGET = 'XOmar/VEILIX-BankBench-clean'
EXPECTED = 7_003_133
TX = {'smoke_transactions': 120, 'standard_transactions': 100_000,
      'large_transactions': 1_000_000, 'stress_transactions': 5_000_000}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify_file(api, repo, revision, remote, local):
    require(remote.size == local.stat().st_size, f'Size mismatch: {remote.rfilename}')
    data = local.read_bytes()
    if remote.lfs is not None:
        require(hashlib.sha256(data).hexdigest() == remote.lfs.sha256,
                f'SHA-256 mismatch: {remote.rfilename}')
    else:
        # Git object IDs are not raw SHA-1 hashes of the file.
        blob = hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()
        if blob != remote.blob_id:
            downloaded = Path(hf_hub_download(repo, remote.rfilename, repo_type='dataset',
                                             revision=revision, token=api.token))
            require(downloaded.read_bytes() == data, f'Content mismatch: {remote.rfilename}')


def main():
    token = get_token()
    require(bool(token), 'Run hf auth login with a write-capable token first.')
    api = HfApi(token=token)
    identity = api.whoami()
    require(identity['name'].lower() in {'xomar', 'shaikomar97'}, 'Wrong Hugging Face account.')
    require(identity.get('auth', {}).get('accessToken', {}).get('role') != 'read', 'Read-only token.')
    source = api.dataset_info(SOURCE, revision=REVISION, files_metadata=True)
    require(source.sha == REVISION, 'Unexpected source revision.')
    source_files = {f.rfilename: f for f in source.siblings}
    require(len(source_files) == 394, 'Unexpected source file count.')
    print('Downloading pinned original snapshot; existing HF cache is reused.', flush=True)
    root = Path(snapshot_download(SOURCE, repo_type='dataset', revision=REVISION, token=token, max_workers=6))
    for path, remote in source_files.items():
        verify_file(api, SOURCE, REVISION, remote, root / path)
    print('All original snapshot files verified against Hub metadata.', flush=True)
    original = (root / 'README.md').read_text(encoding='utf-8')
    _, header, body = original.split('---', 2)
    meta = yaml.safe_load(header)
    configs = meta['configs']
    require(len(configs) == 43, 'Expected 43 configurations.')
    require(len({c['config_name'] for c in configs}) == 43, 'Duplicate config names.')
    parquet = {p for p in source_files if p.endswith('.parquet')}
    used = Counter()
    counts = {}
    for config in configs:
        name = config['config_name']
        counts[name] = {}
        for entry in config['data_files']:
            split = entry['split']
            require(split not in counts[name], f'Duplicate split: {name}/{split}')
            patterns = entry['path']
            if isinstance(patterns, str):
                patterns = [patterns]
            files = sorted({p for p in parquet if any(fnmatchcase(p, pattern) for pattern in patterns)})
            require(bool(files), f'No Parquet files: {name}/{split}')
            used.update(files)
            counts[name][split] = sum(pq.ParquetFile(root / p).metadata.num_rows for p in files)
        print(f'{name:30} {sum(counts[name].values()):>12,}', flush=True)
    require(set(used) == parquet and all(n == 1 for n in used.values()), 'Unmapped or multiply mapped Parquet files.')
    for name, expected in TX.items():
        require(sum(counts[name].values()) == expected, f'Wrong transaction count: {name}')
    require(counts['privacy_challenge'] == {'train': 80_000, 'validation': 10_000, 'test': 10_000}, 'Wrong privacy challenge counts.')
    total = sum(sum(splits.values()) for splits in counts.values())
    require(total == EXPECTED, f'Expected {EXPECTED:,}; counted {total:,}. Investigate before publication.')
    print(f'Verified {total:,} rows in {len(parquet)} Parquet files.', flush=True)
    # Keep every existing mapping and all data bytes; only improve visible metadata.
    meta['size_categories'] = ['1M<n<10M']
    # Prioritize the largest real configuration for the fresh viewer's initial preview.
    for config in configs:
        config.pop('default', None)
        if config['config_name'] == 'stress_transactions':
            config['default'] = True
    summary = '\n\n## Verified release at a glance\n\n'
    summary += f'**{total:,} synthetic records · 43 configurations · 6,100,120 banking transactions · 100,000 privacy challenges.**\n\n'
    summary += 'Counts measured from the Parquet file metadata at the pinned source revision. The Hub viewer may report a smaller count while indexing is pending.\n\n'
    summary += '| Configuration | Rows |\n| --- | ---: |\n'
    summary += '\n'.join(f'| {name} | {sum(splits.values()):,} |' for name, splits in counts.items())
    summary += '\n\n'
    body = body.replace(SOURCE, TARGET)
    # Keep the original release marker, documentation, licence and provenance.
    lines = body.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.startswith('# '):
            lines.insert(i + 1, summary)
            break
    else:
        lines.insert(0, summary)
    card = ('---\n' + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True) + '---\n' + ''.join(lines)).encode('utf-8')
    print(f'Creating NEW private repository: {TARGET}', flush=True)
    # Refuse an existing target, rather than overwriting or deleting it.
    try:
        api.dataset_info(TARGET)
    except RepositoryNotFoundError:
        pass
    else:
        raise RuntimeError(f'{TARGET} already exists; inspect it before retrying.')
    api.create_repo(TARGET, repo_type='dataset', private=True, exist_ok=False)
    initial = api.dataset_info(TARGET).sha
    operations = [CommitOperationAdd(path_in_repo=p, path_or_fileobj=str((root / p).resolve()))
                  for p in sorted(source_files) if p != 'README.md']
    operations.append(CommitOperationAdd(path_in_repo='README.md', path_or_fileobj=card))
    commit = api.create_commit(TARGET, repo_type='dataset', operations=operations,
                               parent_commit=initial, commit_message='Publish complete verified BankBench release')
    remote = api.dataset_info(TARGET, files_metadata=True)
    require(remote.sha == commit.oid, 'Target changed during publication.')
    inventory = {f.rfilename: f for f in remote.siblings}
    require(set(inventory) == set(source_files), 'Target inventory mismatch.')
    for p, f in inventory.items():
        if p == 'README.md':
            downloaded = Path(hf_hub_download(TARGET, p, repo_type='dataset', revision=remote.sha, token=token))
            require(downloaded.read_bytes() == card, 'Target card mismatch.')
        else:
            verify_file(api, TARGET, remote.sha, f, root / p)
    print('All staged files verified; making the new repository public.', flush=True)
    api.update_repo_settings(TARGET, repo_type='dataset', private=False)
    public = HfApi(token=False).dataset_info(TARGET, files_metadata=True)
    require(not public.private and public.sha == remote.sha, 'Public verification failed.')
    print(json.dumps({'repository': f'https://huggingface.co/datasets/{TARGET}', 'revision': public.sha,
                      'rows_verified': total, 'configurations': len(configs), 'files': len(inventory),
                      'parquet_files': len(parquet), 'bytes': sum(f.size or 0 for f in public.siblings),
                      'source_unchanged_by_script': SOURCE}, indent=2))
    print('Original repository was not modified. Viewer indexing is separate.')


if __name__ == '__main__':
    main()
