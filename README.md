# Headset Controller

Controlador desktop completo para o **Headset USB (`GeneralPlus 1b3f:2008`)** e o **Microfone `Fifine K658 (3142:0658)`** rodando nativamente sobre **PipeWire 1.6 + ALSA + PyQt5** no KDE Plasma.

## Recursos
- **Áudio & Equalizador em Tempo Real (10 Bandas):** EQ paramétrico nativo via PipeWire `filter-chain` (32 Hz a 16 kHz) com curva gráfica ao vivo, controle de pré-amplificação, volume, balanço L/R, mute rápido, troca instantânea de saída (Headset USB / P2 Fifine K658 / HDMI) e 6 presets (`Estúdio Flat`, `Música / Hi-Fi`, `Jogos FPS`, `Bass Boost`, `Voz / Podcast`, `Cinema`).
- **Espectro ao vivo:** barras atrás da curva do equalizador mostram o que está tocando no headset, já com o EQ aplicado. Só funciona com a página à vista e não grava nada. Precisa do `python-numpy`; sem ele, o app abre normalmente, sem as barras.
- **Preset "Música Clara":** para fones de som abafado: menos grave, menos médio-grave, voz mais à frente e sem a sala, que volta ao escolher outro preset.
- **Som Espacial & Virtual Surround 7.1:** ambiência estéreo via LV2 `Dragonfly Early Reflections` + modo **Virtual Surround 7.1 Real (8 canais Binaural HRIR)** com radar visual e teste de canais.
- **Tratamento de voz (Fifine K658):** cadeia em tempo real (~33 ms) com **remoção de ruído por rede neural (RNNoise)** + corte automático entre falas, **filtro "Só a minha voz"** (silencia vozes mais fracas que a sua, com calibração), corte de graves, equalizador de voz, de-esser, compressor e limitador (LSP Plugins). 5 presets, medidores ao vivo e teste "original x tratado" (gravação só em memória). Os aplicativos usam o microfone virtual **`Fifine K658 (Voz Tratada)`**.
- **Microfone & Identificação de Driver:** ganho, mute rápido, **retorno da própria voz no headset** (tratada ou direta, com volume), controle do retorno direto por hardware (Sidetone ALSA) + **scanner completo de driver do kernel (`snd-usb-audio`), USB ID, controladora/hub USB, taxas de amostragem e controles ALSA**.
- **Fone Profissional:** corrige o próprio Headset USB para o equilíbrio de um fone de produção musical, em tudo que passa pelo motor de som, sem eco, sala ou 7.1. Parte de uma estimativa (mediana de 10 headsets gamer fechados medidos) e pode ser acertado com um **teste de ouvido** de 8 sons (curva de igual sonoridade ISO 226). Não se aplica a outras saídas. Ao desligar, equalizador e efeitos voltam como estavam.
- **Painel Anti-Travamento (PipeWire):** monitor ao vivo de erros/XRUNs, botão **Destravar / Reiniciar Headset (1 clique)**, trava do perfil estável (`output:analog-stereo` sem a entrada mono defeituosa) e seletor de buffer (`256 / 512 / 1024 / 2048`).
- **Integração com KDE Plasma:** ícone na bandeja do sistema (`QSystemTrayIcon`), atalho no menu de aplicativos e proteção de instância única.

## Como executar
```bash
/home/vini/Documentos/projetos/headset-controller/run.sh
```
Ou abra **Headset Controller** diretamente no menu de aplicativos do KDE!

O plugin de voz (`native/voice_denoise.c`) é compilado sozinho quando necessário (requer `gcc` e o pacote `rnnoise`); para compilar à mão, use `native/build.sh`.
