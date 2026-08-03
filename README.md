# CMMM Printer Studio

a cmmm printer maker i made

draw pixels or press `Ctrl+T` for text

pick the reset space then copy the generated code into cmmm

made by DanielAtias

## download

[get the newest windows version here](../../releases/latest)

extract the zip

open `CMMM Printer Studio.exe`

the source is here too so you can check it yourself

## status

current version `1.5.1 Beta`

still working on speed for huge printers and fixing stuff

## main stuff

huge grid with pan and zoom

pen and selector

copy paste move delete rotate and flip

save selection clipboards as named schematics and copy them back later

four text fonts

yellow line for drawing size

green line for reset space

save projects as `.cmmmps`

generate cmmm level code

switch between smaller laggier and less laggy larger printer designs

open a full printer preview and watch the machine print tick by tick

optional 10 second lag heat map shows readable weighted workload hotspots without hiding block icons

printer preview uses the actual original icons from your installed cmmm game

editor blocks use the actual right facing mover icon from your installed cmmm game

printer blocks move smoothly and keep running after the first print

preview text and printers face the same way as they do in cmmm

yellow preview output is the drawing and green output is reset space

smooth continuous WASD movement with live Ctrl speed changes

full optimizations are on by default

empty printer structures are removed from large sparse builds

empty gaps inside printer routes are merged by default

blank rows in the thing you draw still print exactly the same

new compact printer bottom removes the old useless blocks

gap merging compact and legacy options are still available in settings

option to keep going past 1000 by 1000

## quick start

1. draw something or press `Ctrl+T` for text

2. set blank reset blocks

3. press generate printer

4. copy the cmmm code

5. import it in cmmm

6. save the project if you wanna edit it later

## controls

`1` pen

`2` selector

`WASD` move

hold `Ctrl` to move faster

`Q` and `E` rotate

`Shift+Q` and `Shift+E` flip

`Ctrl+T` text

`Ctrl+Enter` generate

mouse wheel zoom

`F` fit drawing

## text

press `Ctrl+T`

type whatever you want

pick a font and spacing

copy to selector and place it

uppercase lowercase numbers and symbols supported

## files

`.cmmmps` editable project

`.cmmmprinter` older project

`.txt` cmmm level code

## source

python 3.11 or newer with tkinter

on windows open `RUN CMMM PRINTER STUDIO.bat`

no extra runtime packages

## license

[MIT License](LICENSE)

not official or connected to the cmmm developers

cmmm icons are not included the editor and preview read them from your own cmmm install

## creator

DanielAtias
