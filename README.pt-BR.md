# Software Ad Motion

Skill open source para reconstruir anúncios de software — ou qualquer motion design — como animações editáveis em HTML/SVG e medir as diferenças quadro a quadro. O agente mede cores, posições, timing e easing direto dos frames em vez de chutar, renderiza de forma determinística e compara cada frame com o original.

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

Instale FFmpeg e ffprobe e verifique as ferramentas (cerca de um minuto):

```bash
python scripts/selftest.py
```

Disponibilize a pasta ao agente como skill. No Claude Code, clone ou copie para `~/.claude/skills/software-ad-motion` (todos os projetos) ou `.claude/skills/software-ad-motion` (um projeto). Exemplo de pedido: "Use Software Ad Motion para reconstruir este vídeo em uma animação editável. Preserve os textos, a composição, os movimentos e o timing. Compare todos os frames."

A skill orienta a reconstrução de cenas pelo agente; os scripts analisam, medem, renderizam e comparam. Não é um conversor autônomo de vídeo em código.

## Ferramentas

| Script | Função |
|---|---|
| `analyze_video.py` | Todos os frames nos timestamps originais, conversão de cor explícita (BT.709/BT.601), contact sheets, cortes candidatos |
| `inspect_frame.py` | Zoom com régua em pixels; referência / render / diferença lado a lado |
| `sample_color.py` | Cores exatas; séries de luminância ou opacidade para fades |
| `track_element.py` | Posição/escala subpixel por frame; séries para easing; erro em px do render contra a referência |
| `fit_easing.py` | Ajuste de cubic-bezier (inclui Easy Ease do After Effects) e de mola amortecida |
| `render_video.py` | Render determinístico: trechos parciais, workers paralelos, motion blur, supersampling, auditoria de fonte, MP4 BT.709 com tags |
| `compare_frames.py` | Comparação estrita, piso de ruído do codec, SSIM, mapas de erro por cena, linha do tempo, piores frames, aviso de motion blur ausente ou excessivo |
| `diagnose_offsets.py` | Quantos frames adiantado/atrasado, quantos pixels deslocado e nitidez das bordas em movimento, por cena e região |
| `selftest.py` | Teste de ponta a ponta de todas as ferramentas no starter |

O starter aceita `?ref=caminho/reference.json` para sobrepor a referência em modo diferença durante o ajuste. Veja também [After Effects → web](references/after-effects-to-web.md).

## Estudo de caso

O teste de 33,633 s teve 1.009 frames comparados, todos nos timestamps originais. O resultado ainda apresentou diferenças no vidro, tipografia e transições. Esses números são anteriores ao pipeline de cor atual, ao piso de ruído, ao motion blur e às ferramentas de medição; o benchmark ainda não foi refeito com eles. Veja as [métricas e limitações](examples/glass/README.md).

## Créditos

Adaptação das ideias e de partes de [Motion2Code](https://github.com/lovisdotio/motion2code) (Lovis Odin) e [Reanimate](https://github.com/NiazMorshed2007/reanimate) (Niaz Morshed). Consulte [origens](references/upstream.md), [licenças preservadas](references/licenses/) e a [licença MIT](LICENSE). Obras audiovisuais, marcas e materiais de terceiros não estão abrangidos pela licença do código.
