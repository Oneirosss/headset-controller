# Headset Controller

Controlador desktop completo para o **Headset USB (`GeneralPlus 1b3f:2008`)** e o **Microfone `Fifine K658 (3142:0658)`** rodando nativamente sobre **PipeWire 1.6 + ALSA + PyQt5** no KDE Plasma.

## Recursos
- **Áudio & Equalizador em Tempo Real (10 Bandas):** EQ paramétrico nativo via PipeWire `filter-chain` (32 Hz a 16 kHz) com curva gráfica ao vivo, controle de pré-amplificação, volume, balanço L/R, mute rápido, troca instantânea de saída (Headset USB / P2 Fifine K658 / HDMI) e 6 presets (`Estúdio Flat`, `Música / Hi-Fi`, `Jogos FPS`, `Bass Boost`, `Voz / Podcast`, `Cinema`).
- **Preset "Música Clara":** para fones de som abafado: menos grave, menos médio-grave, voz mais à frente e sem a sala, que volta ao escolher outro preset.
- **Som Espacial & Virtual Surround 7.1:** ambiência estéreo via LV2 `Dragonfly Early Reflections` + modo **Virtual Surround 7.1 Real (8 canais Binaural HRIR)** com radar visual e teste de canais.
- **Tratamento de voz (Fifine K658):** cadeia em tempo real (~33 ms) com **remoção de ruído por rede neural (RNNoise)** + corte automático entre falas, **filtro "Só a minha voz"** (silencia vozes mais fracas que a sua, com calibração), corte de graves, equalizador de voz, de-esser, compressor e limitador (LSP Plugins). 5 presets, medidores ao vivo e teste "original x tratado" (gravação só em memória). Os aplicativos usam o microfone virtual **`Fifine K658 (Voz Tratada)`**.
- **Microfone & Identificação de Driver:** ganho, mute rápido, **retorno da própria voz no headset** (tratada ou direta, com volume), controle do retorno direto por hardware (Sidetone ALSA) + **scanner completo de driver do kernel (`snd-usb-audio`), USB ID, controladora/hub USB, taxas de amostragem e controles ALSA**.
- **Modo Estúdio (gravar música):** um clique deixa o som neutro (sem EQ, sala ou 7.1), baixa o buffer para 256 amostras e liga o microfone direto nas faixas do Ardour, no lugar da voz tratada. Traz medidor de nível de gravação e aviso de estouro. Ao desligar, tudo volta como estava, inclusive o ganho do microfone.
- **Painel Anti-Travamento (PipeWire & Ardour 9):** monitor ao vivo de erros/XRUNs, botão **Destravar / Reiniciar Headset (1 clique)**, trava do perfil estável (`output:analog-stereo` sem a entrada mono defeituosa), seletor de buffer (`256 / 512 / 1024 / 2048`) e limpeza de conexões USB conflitantes no Ardour 9.
- **Integração com KDE Plasma:** ícone na bandeja do sistema (`QSystemTrayIcon`), atalho no menu de aplicativos e proteção de instância única.

## Como executar
```bash
/home/vini/Documentos/projetos/headset-controller/run.sh
```
Ou abra **Headset Controller** diretamente no menu de aplicativos do KDE!

O plugin de voz (`native/voice_denoise.c`) é compilado sozinho quando necessário (requer `gcc` e o pacote `rnnoise`); para compilar à mão, use `native/build.sh`.
