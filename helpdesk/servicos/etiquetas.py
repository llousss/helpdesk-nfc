"""Endereço e QR Code das etiquetas (/e/<código>). URL_ETIQUETAS não pode mudar depois de imprimir as etiquetas."""
from functools import lru_cache

from markupsafe import Markup

try:  # QR Code das etiquetas (pip install segno). Sem ele, o resto do sistema funciona normalmente.
    import segno
except ImportError:  # pragma: no cover
    segno = None


def url_etiqueta(base, codigo):
    return f'{base}/e/{codigo}'


@lru_cache(maxsize=2048)
def _qr_svg(texto):
    return segno.make(texto, error='m').svg_inline(scale=1, border=0, omitsize=True, dark='#000000',
                                                   light='#ffffff', svgclass='qr')


def qr_url(url):
    """QR Code (SVG inline, escala pelo CSS) de um endereço qualquer, ex.: a raiz do portal no cartaz dos setores."""
    if segno is None:  # pragma: no cover
        return Markup('<span class="qr-faltando">QR indisponível<br>(instale segno)</span>')
    return Markup(_qr_svg(url))  # noqa: S704 (SVG gerado pelo segno; o texto vai codificado, não como HTML)


def qr(base, codigo):
    return qr_url(url_etiqueta(base, codigo))
