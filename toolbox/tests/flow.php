<?php
function a() {}
function b() {}
function unused() { a(); }
a();
if ($x) { b(); } elseif ($y) { a(); } else { system("ls"); }
while ($i < 3) { strlen("x"); }
$x && b();
$z = $x ? a() : b();
if (false) { system("never"); }
exit(0);
b();
