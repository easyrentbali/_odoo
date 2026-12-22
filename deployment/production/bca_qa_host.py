"""Checkpointed temporary hosted bank QA, using a separate least-privilege database.

No live company financial records, existing users, images or routes are changed.
The QA service has no scheduler, email, database listing or production DB access.
"""
from datetime import datetime, timezone
from pathlib import Path
import argparse
import base64
import copy
import hashlib
import json
import re
import secrets
import subprocess
from access import Kube, STATE, private_json
from admission import quantity
from common import read_env, DEPLOYMENT_ENV
from cloudflare import Cloudflare
from manifests import obj, deployment, service, resources

DATABASE = 'accounting_bca_qa_20261223_hosted'
ROLE = 'erb_bca_qa_20261223'
NAME = 'bca-qa-20261223'
HOST = 'bca-qa-odoo.intra.easyrentbali.com'
CHECKPOINT = STATE.parent / 'sync-20261222' / 'odoo-bca-hosted-qa.private.json'
NODE = 'hostdzire-worker-3'


def admit(k):
    node = k.request('/api/v1/nodes/' + NODE)
    conditions = {row['type']: row['status'] for row in node['status']['conditions']}
    if conditions.get('Ready') != 'True' or any(conditions.get(key) != 'False' for key in ('DiskPressure', 'MemoryPressure', 'PIDPressure')):
        raise ValueError('QA node health admission failed')
    pods = [p for p in k.list('/api/v1/pods') if p['spec'].get('nodeName') == NODE and p['status']['phase'] not in ('Succeeded', 'Failed')]
    if any(p['metadata']['namespace'] == 'accounting-odoo' and p['metadata'].get('labels', {}).get('app.kubernetes.io/name') == NAME for p in pods):
        raise ValueError('QA app already exists; inspect exact checkpoint instead of provisioning again')
    reserved = {key: sum(max(sum(quantity(c.get('resources', {}).get('requests', {}).get(key, 0)) for c in p['spec']['containers']),
        max([quantity(c.get('resources', {}).get('requests', {}).get(key, 0)) for c in p['spec'].get('initContainers', [])] + [0])) for p in pods) for key in ('cpu', 'memory')}
    metrics = k.request('/apis/metrics.k8s.io/v1beta1/nodes/' + NODE)
    free = quantity(node['status']['allocatable']['memory']) - max(reserved['memory'], quantity(metrics['usage']['memory']))
    if free < 1280 * 1024**2 or quantity(node['status']['allocatable']['cpu']) - reserved['cpu'] < .25:
        raise ValueError('QA capacity requires a specific decision; no unrelated eviction or spending')
    return {'node': NODE, 'free_mi': int(free / 1024**2), 'qa_request_mi': 768, 'reserve_mi': 512}


def prepare(resume_transfer=False):
    if CHECKPOINT.exists() != resume_transfer:
        raise ValueError('QA checkpoint differs; inspect exact state and use only the matching transfer continuation')
    k = Kube()
    try:
        capacity = admit(k)
        image = json.loads((STATE / 'odoo-image.private.json').read_text())
        live = k.request('/apis/apps/v1/namespaces/accounting-odoo/deployments/odoo')
        if not live['status'].get('readyReplicas') or live['spec']['template']['spec']['containers'][0]['image'] != image['image']:
            raise ValueError('Ready live source image differs')
        backup = json.loads((STATE / 'final-backup-current.private.json').read_text())
        source = backup['databases']['odoo:accounting_full_gdb_20261218']
        file = Path(source['path'])
        if not backup['complete'] or not source['scratch_restore_verified'] or hashlib.sha256(file.read_bytes()).hexdigest() != source['sha256']:
            raise ValueError('Verified recovery source required')
        password = secrets.token_hex(32)
        receipt = json.loads(CHECKPOINT.read_text()) if resume_transfer else {'operation_id': NAME, 'database': DATABASE, 'role': ROLE, 'host': HOST, 'image': image['image'],
            'image_source': image['source_commit'], 'capacity': capacity, 'backup_sha256': source['sha256'],
            'created_at': datetime.now(timezone.utc).isoformat(), 'incremental_cost_forecast_usd': .10,
            'live_financial_writes': False, 'stage': 'prepared', 'qa_password': password}
        if resume_transfer:
            if receipt['stage'] != 'database_created' or receipt['database'] != DATABASE or receipt['role'] != ROLE or receipt['image'] != image['image'] or receipt['backup_sha256'] != source['sha256']:
                raise ValueError('Only the exact un-restored QA database/transfer checkpoint may continue')
            password = receipt['qa_password']
        private_json(CHECKPOINT, receipt)
        def record(stage):
            receipt['stage'] = stage; private_json(CHECKPOINT, receipt)
        values = read_env(DEPLOYMENT_ENV, deployment=True)
        def pg(command, input=None):
            try:
                return k.kubectl(['-n', 'accounting-odoo', 'exec', '-i', 'deployment/postgres', '--', *command], input=input, capture_output=True)
            except subprocess.CalledProcessError as error:
                private_json(CHECKPOINT.with_name('odoo-bca-qa-failure.private.json'),
                    {'stage': receipt['stage'], 'stderr': error.stderr.decode(errors='replace')[-4000:]})
                raise RuntimeError('QA operation failed; inspect private stderr and exact checkpoint before continuing') from None
        existing = pg(['psql', '-U', values['ODOO_DB_USER'], '-d', 'postgres', '-Atc',
            "SELECT datname FROM pg_database WHERE datname='" + DATABASE + "' UNION ALL SELECT rolname FROM pg_roles WHERE rolname='" + ROLE + "'"])
        if existing.stdout.strip() and not resume_transfer:
            raise ValueError('Existing QA database or role has no owning checkpoint; preserve it')
        if resume_transfer:
            if set(existing.stdout.decode().split()) != {DATABASE, ROLE}:
                raise ValueError('QA database/role readback differs')
            tables = pg(['psql', '-U', values['ODOO_DB_USER'], '-d', DATABASE, '-Atc', "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'"])
            if tables.stdout.strip() != b'0':
                raise ValueError('Refusing to repeat any restore into a nonempty QA database')
        else:
            record('database_create_dispatched')
            pg(['psql', '-v', 'ON_ERROR_STOP=1', '-U', values['ODOO_DB_USER'], '-d', 'postgres'],
                (f"CREATE ROLE {ROLE} LOGIN PASSWORD '{password}' NOSUPERUSER NOCREATEDB NOCREATEROLE;\nCREATE DATABASE {DATABASE} OWNER {ROLE};\n").encode())
            record('database_created')
        remote = '/tmp/' + NAME + '.pgdump'
        with file.open('rb') as stream:
            for offset in range(0, source['bytes'], 512 * 1024):
                content = stream.read(512 * 1024)
                script = 'set -eu; n=0; if test -f "$1"; then n=$(stat -c%s "$1"); fi; test "$n" = "$2"; umask 077; base64 -d >> "$1"; stat -c%s "$1"'
                result = pg(['bash', '-c', script, 'sh', remote, str(offset)], base64.b64encode(content))
                if int(result.stdout.strip()) != offset + len(content):
                    raise ValueError('Incomplete QA archive transfer; retain exact offset')
        actual = pg(['sha256sum', remote]).stdout.decode().split()[0]
        if actual != source['sha256']:
            raise ValueError('QA backup transfer checksum differs')
        record('restore_dispatched')
        pg(['pg_restore', '--exit-on-error', '--no-owner', '--no-privileges', '--role', ROLE,
            '-U', values['ODOO_DB_USER'], '-d', DATABASE, remote])
        record('restored')
        conf = ('[options]\naddons_path=/usr/lib/python3/dist-packages/odoo/addons,/opt/accounting-addons\n'
            'data_dir=/var/lib/odoo\ndb_host=postgres\ndb_port=5432\ndb_user=' + ROLE + '\ndb_password=' + password
            + '\ndb_name=' + DATABASE + '\ndbfilter=^' + DATABASE + '$\nlist_db=False\nadmin_passwd=' + secrets.token_hex(32)
            + '\nproxy_mode=True\nworkers=0\nmax_cron_threads=0\ndb_maxconn=8\nhttp_port=8069\nlog_level=warn\n')
        k.apply(obj('odoo', 'Secret', NAME, {'type': 'Opaque', 'stringData': {'odoo.conf': conf}}))
        container = {'name': 'odoo', 'image': image['image'], 'command': ['sh', '-c',
            'while ! test -f /var/lib/odoo/.qa-ready; do sleep 1; done; exec odoo --config=/run/odoo/odoo.conf'],
            'ports': [{'containerPort': 8069}], 'resources': resources('250m', '768Mi', '1536Mi', '1'),
            'volumeMounts': [{'name': 'data', 'mountPath': '/var/lib/odoo'}, {'name': 'config', 'mountPath': '/run/odoo', 'readOnly': True}],
            'readinessProbe': {'httpGet': {'path': '/web/health', 'port': 8069}, 'periodSeconds': 5}}
        manifest = deployment('odoo', NAME, [container], [{'name': 'data', 'emptyDir': {'sizeLimit': '256Mi'}},
            {'name': 'config', 'secret': {'secretName': NAME, 'defaultMode': 0o444}}], NODE)
        k.apply(manifest); k.apply(service('odoo', NAME, 8069))
        record('pod_prepared')
        print('Isolated QA database restored and application pod prepared; seed before enabling its HTTP process')
    finally:
        k.close()


def seed():
    receipt = json.loads(CHECKPOINT.read_text())
    if receipt['stage'] != 'pod_prepared':
        raise ValueError('Seed must follow the exact completed isolated restore')
    k = Kube()
    try:
        receipt['stage'] = 'seed_dispatched'; private_json(CHECKPOINT, receipt)
        source = Path(__file__).with_name('bca_qa_seed.py').read_text()
        result = k.kubectl(['-n', 'accounting-odoo', 'exec', '-i', 'deployment/' + NAME, '-c', 'odoo', '--',
            'odoo', 'shell', '--config=/run/odoo/odoo.conf', '--no-http', '-d', DATABASE], input=source, text=True, capture_output=True)
        rows = [line.split('BCA_QA_SEED=', 1)[1] for line in result.stdout.splitlines() if line.startswith('BCA_QA_SEED=')]
        if len(rows) != 1:
            raise ValueError('Uncertain fixture seed; read native seed checkpoint before retrying')
        receipt['seed'] = json.loads(rows[0]); receipt['stage'] = 'seeded'; private_json(CHECKPOINT, receipt)
        # New sources are stored in the isolated DB. Persist the accepted startup
        # command in the Deployment so a recreated pod needs no ephemeral marker.
        path = '/apis/apps/v1/namespaces/accounting-odoo/deployments/' + NAME
        app = k.request(path)
        template = copy.deepcopy(app['spec']['template'])
        if len(template['spec']['containers']) != 1 or template['spec']['containers'][0]['image'] != receipt['image']:
            raise ValueError('QA startup template differs; retain its seed checkpoint')
        template['spec']['containers'][0]['command'] = ['odoo', '--config=/run/odoo/odoo.conf']
        k.request(path + '?fieldManager=accounting-zeabur', 'PATCH', {'spec': {'template': template}}, content_type='application/merge-patch+json')
        print('Isolated sample fixture committed; native HTTP process enabled with cron and email disabled')
    finally:
        k.close()


def certificate():
    receipt = json.loads(CHECKPOINT.read_text())
    if receipt['stage'] not in ('seeded', 'certificate_requested'):
        raise ValueError('A complete isolated fixture is required before requesting its dedicated certificate')
    k = Kube()
    try:
        platform = k.request('/apis/cert-manager.io/v1/clusterissuers/platform-native-dns01')
        acme = copy.deepcopy(platform['spec']['acme'])
        if acme.get('server') != 'https://acme-v02.api.letsencrypt.org/directory' or acme.get('privateKeySecretRef') != {'name': 'platform-acme-account'}:
            raise ValueError('Verified platform ACME identity differs')
        solvers = [row for row in acme['solvers'] if row.get('dns01', {}).get('cloudflare', {}).get('apiTokenSecretRef') == {'name': 'platform-cloudflare-dns', 'key': 'api-token'}]
        if len(solvers) != 1:
            raise ValueError('Verified platform DNS workflow differs')
        acme['solvers'] = [{'dns01': solvers[0]['dns01'], 'selector': {'dnsNames': [HOST, 'bca-qa-erpnext.intra.easyrentbali.com']}}]
        # A separate allowlisted QA issuer preserves every existing platform solver selector.
        issuer = obj('odoo', 'ClusterIssuer', 'accounting-bca-qa-dns01', {'spec': {'acme': acme}}, 'cert-manager.io/v1', cluster=True)
        k.apply(issuer)
        manifest = obj('odoo', 'Certificate', NAME, {'spec': {'secretName': NAME + '-tls', 'dnsNames': [HOST],
            'issuerRef': {'name': 'accounting-bca-qa-dns01', 'kind': 'ClusterIssuer'}}}, 'cert-manager.io/v1')
        old = k.request('/apis/cert-manager.io/v1/namespaces/accounting-odoo/certificates/' + NAME, missing=True)
        if old and (old['spec']['secretName'] != NAME + '-tls' or old['spec']['dnsNames'] != [HOST]
            or old['metadata'].get('labels', {}).get('app.kubernetes.io/managed-by') != 'accounting-zeabur'):
            raise ValueError('Existing QA certificate differs; preserve it')
        result = old if old and old['spec']['issuerRef'] == manifest['spec']['issuerRef'] else k.apply(manifest)
        receipt['certificate_uid'] = result['metadata']['uid']; receipt['stage'] = 'certificate_requested'; private_json(CHECKPOINT, receipt)
        print('Dedicated isolated QA certificate requested; no public route has been opened')
    finally:
        k.close()


def publish():
    receipt = json.loads(CHECKPOINT.read_text())
    if receipt['stage'] != 'certificate_requested':
        raise ValueError('Inspect the exact certificate checkpoint before publishing QA')
    k = Kube()
    try:
        cert = k.request('/apis/cert-manager.io/v1/namespaces/accounting-odoo/certificates/' + NAME)
        if cert['metadata']['uid'] != receipt['certificate_uid'] or not any(c['type'] == 'Ready' and c['status'] == 'True' for c in cert.get('status', {}).get('conditions', [])):
            raise ValueError('Wait for the existing certificate operation; do not create a second certificate')
        app = k.request('/apis/apps/v1/namespaces/accounting-odoo/deployments/' + NAME)
        if not app['status'].get('readyReplicas') or app['spec']['template']['spec']['containers'][0]['image'] != receipt['image']:
            raise ValueError('The isolated QA application is not ready at its recorded image')
        # Check the private login endpoint before opening the new authenticated route.
        code = "import urllib.request;u='http://127.0.0.1:8069/web/login?db=" + DATABASE + "';r=urllib.request.urlopen(u,timeout=30);assert r.status==200 and b'name=\"password\"' in r.read();print('PRIVATE_LOGIN_READY')"
        k.kubectl(['-n', 'accounting-odoo', 'exec', 'deployment/' + NAME, '--', 'python3', '-c', code], capture_output=True)
        cf = Cloudflare()
        zone = cf.api('GET', 'zones/' + cf.zone)
        if cf.account != '0369cdefda56cab0966bfe7cccb10bdd' or zone['name'] != 'easyrentbali.com':
            raise ValueError('QA DNS provider identity differs')
        path = 'zones/' + cf.zone + '/dns_records'
        records = cf.api('GET', path + '?name=' + HOST)
        if records and (len(records) != 1 or records[0]['type'] != 'A' or records[0]['content'] != '185.99.135.57' or records[0].get('comment') != NAME):
            raise ValueError('Existing QA DNS name is not owned by this operation')
        manifest = obj('odoo', 'Ingress', NAME, {'spec': {'ingressClassName': 'erb-traefik',
            'tls': [{'hosts': [HOST], 'secretName': NAME + '-tls'}], 'rules': [{'host': HOST, 'http': {'paths': [
                {'path': '/', 'pathType': 'Prefix', 'backend': {'service': {'name': NAME, 'port': {'number': 8069}}}}]}}]}}, 'networking.k8s.io/v1')
        manifest['metadata']['annotations'] = {'traefik.ingress.kubernetes.io/router.entrypoints': 'websecure', 'traefik.ingress.kubernetes.io/router.tls': 'true'}
        receipt['stage'] = 'publish_dispatched'; private_json(CHECKPOINT, receipt)
        route = k.apply(manifest)
        if not records:
            records = [cf.api('POST', path, {'type': 'A', 'name': HOST, 'content': '185.99.135.57', 'ttl': 300,
                'proxied': False, 'comment': NAME})]
        receipt['dns_record_id'] = records[0]['id']; receipt['ingress_uid'] = route['metadata']['uid']
        receipt['stage'] = 'published'; private_json(CHECKPOINT, receipt)
        print('Authenticated isolated bank QA published at https://' + HOST + '/web/login?db=' + DATABASE)
    finally:
        k.close()


def repair_assets():
    receipt = json.loads(CHECKPOINT.read_text())
    if receipt['stage'] != 'published' or receipt['database'] != DATABASE or receipt.get('qa_assets_repaired'):
        raise ValueError('Use only the exact published QA asset-repair operation')
    k = Kube()
    try:
        code = "assert env.cr.dbname=='" + DATABASE + "';assets=env['ir.attachment'].search([('url','=like','/web/assets/%')]);count=len(assets);assets.unlink();env.cr.commit();print('QA_ASSETS_REPAIRED='+str(count))"
        result = k.kubectl(['-n', 'accounting-odoo', 'exec', '-i', 'deployment/' + NAME, '--',
            'odoo', 'shell', '--config=/run/odoo/odoo.conf', '--no-http', '-d', DATABASE], input=code, text=True, capture_output=True)
        rows = [line.split('QA_ASSETS_REPAIRED=', 1)[1] for line in result.stdout.splitlines() if line.startswith('QA_ASSETS_REPAIRED=')]
        if len(rows) != 1:
            raise ValueError('QA asset repair needs exact readback')
        receipt['qa_assets_repaired'] = int(rows[0]); private_json(CHECKPOINT, receipt)
        print('Compiled QA assets invalidated for native regeneration; source and sample attachments retained')
    finally:
        k.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('action', choices=['prepare', 'resume-transfer', 'seed', 'certificate', 'publish', 'repair-assets']); args = parser.parse_args()
    if args.action in ('prepare', 'resume-transfer'): prepare(args.action == 'resume-transfer')
    else: {'seed': seed, 'certificate': certificate, 'publish': publish, 'repair-assets': repair_assets}[args.action]()
