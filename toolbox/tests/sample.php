<?php
class Repo {
    public function __construct() { $this->init(); }
    private function init() { error_log("init"); }
    public function fetch($u) { $this->init(); return shell_exec("curl -s " . $u); }
}
function helper($x) { return strtoupper($x); }
function main() {
    $r = new Repo();
    $r->fetch("http://x");
    echo helper("a");
    system("ls -l");
    $d = `date`;
}
main();
?>
