"""A private, disposable WooCommerce install. No host mounts or published ports."""
import contextlib
import hashlib
import json
import secrets
import subprocess
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CACHE = ROOT/'.local'/'source'
CLI = 'wordpress@sha256:763ed3990dea52127095dd77d94affa910569eb1840992887dcd9bc0e7145d0e'
DB = 'mariadb@sha256:a106fece95d9c406df814614fb6c7922df0687a04b38810c794223e12758eca0'
VERSIONS = {'11.4.1': ('wc1141','wc-checksums'), '11.0.2':('wc1102','wc-old-checksums')}

def sha(content):
    return hashlib.sha256(content).hexdigest()

def archive(name, manifest):
    path = CACHE/(name+'.zip')
    checks = json.loads((CACHE/(manifest+'.json')).read_bytes())
    is_core = 'checksums' in checks
    prefix = 'wordpress/' if is_core else 'woocommerce/'
    expected = checks['checksums' if is_core else 'files']
    with zipfile.ZipFile(path) as z:
        names = [i.filename for i in z.infolist() if not i.is_dir()]
        if len(names) != len(expected) or set(names) != {prefix+k for k in expected}:
            raise ValueError(f'Unexpected archive entries: {path.name}')
        for fn in names:
            data, h = z.read(fn), expected[fn[len(prefix):]]
            if (hashlib.md5(data).hexdigest() != h if is_core else sha(data) != h['sha256']):
                raise ValueError('Checksum mismatch: '+fn)
    return path

def docker(*args, data=None, timeout=120):
    r = subprocess.run(['docker',*map(str,args)],input=data,capture_output=True,timeout=timeout)
    if r.returncode:
        raise RuntimeError(f'Docker {args[0]} failed ({r.returncode}): '+r.stderr.decode('utf8','replace')[-1800:])
    return r.stdout

class Store:
    def __init__(self, version):
        self.version = version
        self.name = 'catalog-lab-'+secrets.token_hex(5)
        self.db, self.wp = self.name+'-sql', self.name+'-wp'
        self.receipt = dict(wc=version, db_image=DB, cli_image=CLI, network=self.name, cleanup=False)
        self.admin = secrets.token_hex(16)

    def cmd(self,*args,data=None):
        return docker('exec','-i','-w','/tmp/wordpress',self.wp,*args,data=data)

    def api(self, op, **kwargs):
        request = json.dumps(dict(op=op, **kwargs),ensure_ascii=False).encode()
        result = self.cmd('wp','--user=1','eval-file','/tmp/store.php',data=request)
        marker = b'LAB_JSON:'
        if marker not in result:
            raise RuntimeError('Missing shop result: '+result[-420:].decode(errors='replace'))
        answer = json.loads(result.split(marker,1)[1].splitlines()[0])
        if answer['wc'] != self.version or answer['wp'] != '7.1':
            raise ValueError('Unexpected shop versions')
        return answer

    def load(self,csv,update=True,**kw):
        return self.api('load',csv=csv,update=update,**kw)

    def state(self):
        return self.api('state')

    def snapshot(self,label):
        if not label.isalnum():
            raise ValueError(label)
        docker('exec',self.db,'sh','-ec',
               'mariadb-dump -uroot --skip-comments --add-drop-table shop > /tmp/'+label+'.sql')

    def restore(self,label):
        if not label.isalnum():
            raise ValueError(label)
        docker('exec',self.db,'sh','-ec','mariadb -uroot shop < /tmp/'+label+'.sql')

    def install(self, stack):
        core, plugin = archive('wp71','wp-checksums'), archive(*VERSIONS[self.version])
        self.receipt['archives'] = {p.name:sha(p.read_bytes()) for p in (core,plugin)}
        docker('network','create','--internal',self.name)
        stack.callback(docker,'network','rm',self.name)
        def run(name,*tail):
            docker('run','--name',name,'--network',self.name,'--label','catalog.pilot='+self.name,'-d',*tail)
            stack.callback(docker,'rm','-fv',name)
        # Disposable test database reachable only inside this per-run, private network.
        run(self.db,'--tmpfs','/var/lib/mysql:rw,size=768m','--network-alias','db',
            '-e','MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1','-e','MARIADB_DATABASE=shop',
            DB,'--skip-log-bin','--innodb-flush-log-at-trx-commit=2')
        run(self.wp,'--entrypoint','sleep',CLI,'infinity')
        for p, remote in [(core,'wp.zip'),(plugin,'wc.zip'),(ROOT/'store.php','store.php')]:
            docker('cp',p,self.wp+':/tmp/'+remote)
        docker('exec',self.wp,'sh','-ec','cd /tmp && unzip -q wp.zip && unzip -q wc.zip -d wordpress/wp-content/plugins')
        for _ in range(50):
            if docker('exec',self.db,'sh','-c',
                      'if healthcheck.sh --connect --innodb_initialized; then echo READY; fi').strip().endswith(b'READY'):
                break
            time.sleep(0.7)
        else:
            raise RuntimeError('MariaDB initialization failed')
        self.cmd('wp','config','create','--dbname=shop','--dbuser=root','--dbpass=','--dbhost=db',
                 '--skip-salts','--extra-php',data=b"define('WP_HTTP_BLOCK_EXTERNAL',true);\ndefine('DISABLE_WP_CRON',true);\ndefine('WP_ENVIRONMENT_TYPE','local');\n")
        self.cmd('wp','core','install','--url=http://shop.invalid','--title=CatalogLab','--admin_user=lab',
                 '--admin_email=shop@example.invalid','--admin_password='+self.admin,'--skip-email')
        self.cmd('wp','plugin','activate','woocommerce')
        state = self.state()
        if state['products']:
            raise RuntimeError('Nonempty test shop')
        self.receipt.update(wp=state['wp'],db=state['db'],php=state['php'])
        self.snapshot('clean')

@contextlib.contextmanager
def shop(version='11.4.1'):
    store = Store(version)
    with contextlib.ExitStack() as stack:
        store.install(stack)
        yield store
    if docker('ps','-aq','--filter','label=catalog.pilot='+store.name).strip():
        raise RuntimeError('Unclean shop shutdown')
    store.receipt['cleanup'] = True
