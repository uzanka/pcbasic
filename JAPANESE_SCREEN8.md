# PC-BASIC 2.0.8: Japanese text in SCREEN 8

This source modification addresses two independent requirements:

1. Enable DBCS/fullwidth processing for graphics modes, including SCREEN 8.
2. The bundled 8-pixel ROM font is SBCS-only. For DBCS codepages, CJK glyphs are
   taken from the bundled 16x16 Unifont and reduced vertically to 16x8 for the
   640x200 SCREEN 8 text cell.

## Windows launch

Use a Japanese Shift-JIS codepage explicitly:

```bat
pcbasic.exe --codepage 932
```

If using the Python package from a source checkout:

```bat
python -m pcbasic --codepage 932
```

The BASIC program must supply Japanese text in codepage 932 (Shift-JIS).
This patch does not add a Japanese IME or change the encoding of external
program files.

## Test

```basic
SCREEN 8
PRINT "ABC あいう 日本語"
```

Expected: ASCII remains 8 pixels wide; each fullwidth Japanese character uses
a 16-pixel cell. The 16x16 source glyph is vertically reduced to 8 pixels.
