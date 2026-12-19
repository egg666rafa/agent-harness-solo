"""Enable Stock Alibi inside the disposable shop."""
from history import VERSIONS
from store import CACHE, docker, sha

PLUGIN = 'stock-alibi'


def plugin(w):
    p=CACHE/(PLUGIN+'.zip')
    assert sha(p.read_bytes())==VERSIONS[PLUGIN][1]
    docker('cp',p,w.wp+':/tmp/a.zip')
    w.cmd('unzip','-q','/tmp/a.zip','-d','wp-content/plugins')
    w.cmd('wp','--user=1','plugin','list','--skip-update-check')
    w.cmd('wp','--user=1','plugin','activate',PLUGIN)
    w.cmd('wp','--user=1','plugin','is-active',PLUGIN)
