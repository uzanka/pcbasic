# MSX-MUSIC (FM 9ch + PSG 3ch) `PLAY` — `--msx-music`

`pcbasic --msx-music` (または `Session(msx_music=True)`) で、MSX-BASIC 流の `PLAY` と
`CALL MUSIC` が使えます。FM は YM2413 (OPLL) のエミュレーション、PSG は従来の矩形波ボイスです。
リズム音源（`CALL MUSIC` mode 1）にも対応しています。FM 音源には `numpy` が必要です。
FM 出力は SDL2 / PortAudio 音声プラグインで有効です（pygame / beep では PSG のみ）。

## 文法

```
CALL MUSIC [(mode, 0, n1, n2, ..., n9)]
PLAY [#device,] mml1 [, mml2, ...]
```

* `CALL MUSIC` — MSX-MUSIC を初期化。引数なしは `CALL MUSIC(1,0,1,1,1)`。
  `mode` 0 = FM 9 メロディ, 1 = FM 6 メロディ + リズム(FM 7〜9ch をリズム音に使用)。
  `n1..n9` は各 PLAY 文字列に割り当てる FM チャンネル数 (合計は mode0: 9 以下 / mode1: 6 以下)。
  複数チャンネルを割り当てた文字列は、音符ごとに交互のチャンネルで鳴り、前の音の余韻と重なります。
* `PLAY` / `PLAY #0` — PSG。最大 3 文字列。
* `PLAY #2` / `PLAY #3` — MSX-MUSIC。文字列の並び:
  FM メロディ(`CALL MUSIC` の引数の数だけ) → リズム(mode 1 のみ。mode 0 で非空だと Illegal function call)
  → PSG 3 本。`PLAY #1` (MIDI) は未対応で Illegal function call。
* `PLAY` は MSX 同様バックグラウンドで動作し、1 文字列あたり 128 文字のキューが満杯のときだけ待ちます。
  `BEEP` で MML の状態がリセットされます。

## MML

| コマンド | 内容 |
|---|---|
| `A`–`G` `#` `+` `-` 長さ `.` | 音符 (O1–O8, 付点は 1.5 倍ずつ) |
| `N n` / `R n` | 音階番号 0–96 / 休符 |
| `O n` `<` `>` | オクターブ 1–8 |
| `L n` `T n` `V n` | 長さ 1–64 / テンポ 32–255 (既定 120) / 音量 0–15 (既定 8) |
| `Q n` | (FM のみ) 発音割合 1–8 (既定 8) |
| `@n` `@V n` `@W n` | (FM のみ) 音色 0–63 / 微調整音量 0–127 / 状態保持 |
| `Y reg,val` | (FM のみ) OPLL レジスタ直接書き込み (`Y0`–`Y7` でユーザー音色 `@0`) |
| `&` | タイ |
| `{...}n` | 連符 |
| `X 文字列変数;` `=変数;` | サブ文字列 / 数値変数 |
| `S` `M` | PSG のエンベロープ (受理のみ、音には未反映) |

`@1`–`@15` は OPLL 内蔵音色 (Violin, Guitar, Piano, Flute, Clarinet, Oboe, Trumpet, Organ, Horn,
Synthesizer, Harpsichord, Vibraphone, Synth Bass, Acoustic Bass, Electric Guitar)。
`@0` はユーザー音色 (初期値は Piano)。`@16`–`@63` のソフトウェア音色データは未収録で、
`pcbasic.basic.msxmusic.EXTRA_VOICES[n] = (8 bytes)` で与えない限り `@0` と同じ扱いです。

`PLAY(n)`: 0 = 全体、1–3 = PSG、4–12 = FM ch1–9 が演奏中なら -1、そうでなければ 0。

## リズム音源 (mode 1)

`CALL MUSIC(1,0,...)` で OPLL のリズムモードになり、FM の 7〜9ch がバスドラム (ch7)、
ハイハット/スネア (ch8)、タム/シンバル (ch9) になります（メロディは最大 6ch）。
リズム文字列は `CALL MUSIC` の引数の数だけメロディ文字列を並べた **次の文字列** です。

```basic
CALL MUSIC(1,0,1,1,1)
PLAY #2, A$, B$, C$, "BSH8H8S!H!8H8"      ' 4本目がリズム
```

| コマンド | 内容 |
|---|---|
| `B` `S` `M` `C` `H` | バスドラム / スネア / タムタム / シンバル / ハイハット |
| 続けて書いた複数の楽器 | 同時に鳴る (`BSH`)。直後の数字までが 1 拍 |
| 数字 `n` (`.` 可) | それまでの楽器を鳴らし、n 分音符ぶん待つ。省略時は `L` の長さ |
| `!` | 直前の楽器にアクセント (音量は `@A`) |
| `V n` / `@A n` | 通常音符 / アクセント音符の音量 0–15 (`@A` の既定は 15) |
| `R n` `L` `T` `X` `=` `Y` | メロディ文字列と同じ |

`CALL MUSIC` は F-number を推奨値に設定します。`Y40,5` `Y24,153` のように
`Y` でレジスタ (0x16–0x18, 0x26–0x28) を書けば、リズム各音のピッチを変えられます。
MSX の仕様では同時発音は 3 音までとされていますが、本実装は 5 音すべてを許容します。
各拍の終わりでキーオフします。

## 制限 (今回の範囲)

* PSG のハードウェアエンベロープ(`S`/`M`)・ノイズ・`Y` は未実装。
* `CALL VOICE` / `CALL PITCH` / `CALL TRANSPOSE` などは未実装。
* OPLL は浮動小数点による近似エミュレーションで、ビット精度の一致はしません
  (リズム音のノイズは乱数で生成するため、実機とは波形が一致しません)。
