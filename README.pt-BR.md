# Software Ad Motion

Skill open source para reconstruir anúncios de software como animações editáveis e medir as diferenças quadro a quadro.

[English](README.md) · [Instruções da skill](SKILL.md) · [Estudo de caso](examples/glass/README.md)

## Instalação

```bash
git clone https://github.com/untoldstoriesai60-cmd/software-ad-motion.git
cd software-ad-motion
python -m pip install -r scripts/requirements.txt
python -m playwright install chromium
```

Instale FFmpeg e ffprobe e disponibilize a pasta ao agente como skill. Exemplo de pedido: "Use Software Ad Motion para reconstruir este vídeo em uma animação editável. Preserve os textos, a composição, os movimentos e o timing. Compare todos os frames."

A skill orienta a reconstrução de cenas pelo agente; os scripts analisam, renderizam e comparam. Não é um conversor autônomo de vídeo em código.

## Estudo de caso

O teste de 33,633 s teve 1.009 frames comparados, todos nos timestamps originais. O resultado ainda apresentou diferenças no vidro, tipografia e transições. Veja as [métricas e limitações](examples/glass/README.md).

## Créditos

Adaptação das ideias e de partes de [Motion2Code](https://github.com/lovisdotio/motion2code) (Lovis Odin) e [Reanimate](https://github.com/NiazMorshed2007/reanimate) (Niaz Morshed). Consulte [origens](references/upstream.md), [licenças preservadas](references/licenses/) e a [licença MIT](LICENSE). Obras audiovisuais, marcas e materiais de terceiros não estão abrangidos pela licença do código.
