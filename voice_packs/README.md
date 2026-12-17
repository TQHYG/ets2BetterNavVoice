# 自定义本地音频语音包说明 (`voice_packs/`)

将语音切片（`.wav` / `.ogg` / `.mp3`）放入 `voice_packs/default/`（或在 `config.json` 的 `voice_pack.directory` 指定自定义目录），在 TUI 中按 `E` 切换到 `自定义语音包` 即可生效。

## 词条命名规则

默认按词条键名匹配 `<key>.wav` / `<key>.ogg` / `<key>.mp3`，也可在语音包目录放置 `manifest.json` 自定义映射：

```json
{
  "ahead": "qianfang.wav",
  "prepare": "zhunbei.wav",
  "soon": "jijiang.wav",
  "now": "xianzai.wav",
  "left": "zuozhuan.wav",
  "right": "youzhuan.wav",
  "slight_left": "kaozuo.wav",
  "slight_right": "kaoyou.wav",
  "sharp_left": "jizuo.wav",
  "sharp_right": "jiyou.wav",
  "exit_highway": "xiagaosu.wav",
  "roundabout": "huandao.wav",
  "exit_1": "chukou_1.wav",
  "exit_2": "chukou_2.wav",
  "exit_3": "chukou_3.wav",
  "then": "suihou.wav",
  "start_route": "kaishidaohang.wav",
  "arrived": "daodamudidi.wav",
  "rerouted": "chongxinguihua.wav",
  "overspeed": "chaosu.wav",
  "low_fuel": "diyouliang.wav",
  "fatigue": "pilao.wav"
}
```

> **自动回退机制**：当某条播报包含语音包中缺失的词条时，系统会自动无缝回退到 `config.json` 中 `voice_pack.fallback_engine` 指定的 TTS 引擎（默认 `sapi`），不会出现静音或报错。
