# Software Ad Motion

Skill open source para reconstruir anúncios de software como animações editáveis e medir as diferenças quadro a quadro.

[English](README.md) · [Instruções da skill](SKILL.md) · [Estudo de caso](examples/glass/README.md)

## Demonstração lado a lado

![Original da Ramp à esquerda e reconstrução independente à direita](examples/glass/glass-comparison.gif)

*Três trechos de um segundo, nos mesmos timestamps da referência. GIF a 10 fps; [MP4 comparativo sem áudio](examples/glass/glass-comparison.mp4) com os 90 frames dos trechos a 30 fps.*

[Publicação original da Ramp](https://x.com/rampglass/status/2124885462921904233) · [Métricas e diferenças restantes](examples/glass/README.md)

Os trechos de terceiros não são abrangidos pela licença MIT do código. Demonstração técnica independente, sem vínculo com a Ramp.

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
