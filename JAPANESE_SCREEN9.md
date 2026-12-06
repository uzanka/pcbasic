# PC-BASIC 2.0.8: Japanese text in SCREEN 9

This builds on the SCREEN 8 Japanese-text modification. SCREEN 9 uses a
640x350 graphics mode with a 14-pixel text cell. The bundled 14-pixel font
does not contain CJK glyphs, so this change derives 16x14 glyphs from the
bundled 16x16 Unifont for DBCS codepages. ASCII remains on the existing
14-pixel font; Japanese fullwidth characters occupy 16x14 pixels.

Launch on Windows with Shift-JIS codepage 932:

```bat
pcbasic.exe --codepage 932
```

Test:

```basic
SCREEN 9
PRINT "ABC あいう 日本語"
```

This source change does not add IME input or convert the encoding of
external BASIC program files.
