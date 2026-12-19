"""Fetch only the pinned WordPress, WooCommerce and stock history archives."""
import argparse
from urllib.request import Request, urlopen

from retail import CONTRACT
from store import CACHE, ROOT, sha

ASSETS = {
    "wp71.zip": [
        "https://wordpress.org/wordpress-7.1.zip",
        "d1ae02b5ae18428031ffc3943659fa87ab361d827f4aa804adf9276e4dc75df6"
    ],
    "wp-checksums.json": [
        "https://api.wordpress.org/core/checksums/1.0/?version=7.1&locale=en_US",
        "497368d7b1fa80645b0a60286fbcbe675e0da45864833e0be58f152b72f95052"
    ],
    "wc1141.zip": [
        "https://downloads.wordpress.org/plugin/woocommerce.11.4.1.zip",
        "6070f03b539574e8f74e1fecbe46f310f8319bdc5b75e67f2c080c1f0834b478"
    ],
    "wc-checksums.json": [
        "https://downloads.wordpress.org/plugin-checksums/woocommerce/11.4.1.json",
        "bfcbad521b2ef357fbea4636f037b49c0923eb9e3755d4edd70b3bee091cc82d"
    ],
    "stock-alibi.zip": [
        "https://downloads.wordpress.org/plugin/stock-alibi.1.0.1.zip",
        "632c34595c089980373e5620829f1fdc689058d86227a192197130b78e200d8d"
    ]
}


def prepare(fetch=False):
    CACHE.mkdir(parents=True, exist_ok=True)
    (ROOT / '.local/tmp').mkdir(parents=True, exist_ok=True)
    for filename, (url, expected) in (ASSETS | CONTRACT['assets']).items():
        if filename.startswith('uci-'):
            continue
        path = CACHE / filename
        if fetch and not path.exists():
            with urlopen(Request(url, headers={'User-Agent': 'CommerceAgentLab/2.0'}), timeout=150) as res:
                data = res.read(70_000_001)
            if sha(data) != expected:
                raise ValueError('Download changed: ' + filename)
            with path.open('xb') as f:
                f.write(data)
        if not path.is_file() or sha(path.read_bytes()) != expected:
            raise ValueError('Missing or changed: ' + filename)
        print('Verified', filename)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--fetch', action='store_true', help='download missing public files')
    prepare(parser.parse_args().fetch)
