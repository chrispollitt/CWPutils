#!/usr/bin/perl
use strict;
package Util;
sub trim { my $s = shift; $s =~ s/^\s+|\s+$//g; return $s; }
package main;
sub log_it { print "log: @_\n"; }
sub run_cmd { my $c = shift; log_it("running $c"); my $out = `uname -a`; system("ls", "-l"); return $out; }
sub walk { my $n = shift; return if $n <= 0; log_it($n); walk($n-1); }
my $x = Util::trim("  hi  ");
run_cmd("date");
walk(3);
open(my $fh, "-|", "ps aux") or die;
open(P, "sort file |");
log_it "done";
