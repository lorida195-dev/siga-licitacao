"""Junta resultados/textos/*.txt em 64 pacotes JSON para o app (o artifact aceita no máximo 512 arquivos).
Uso: python3 empacotar_textos.py PASTA_DESTINO"""
import sys
from pathlib import Path
sys.argv = sys.argv[:1] + sys.argv[1:]
import radar
destino = Path(sys.argv[1] if len(sys.argv) > 1 else "textos_pacotes")
radar.empacotar_textos(Path(__file__).parent / "resultados" / "textos", destino)
