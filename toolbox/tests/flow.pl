sub a { print "a" }
sub b { print "b" }
sub unused { a() }
a();
b() if $x;
system("ls") unless $y;
open(F, "x") or die "no";
foreach my $i (1..3) { a(); }
exit 0;
b();
