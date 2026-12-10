<?php

$menuEntries = array(
    array(
        'text' => 'Naughty or Nice',
        'type' => 'content',
        'page' => 'content.php',
        'wrap' => 1
    )
);

foreach ($menuEntries as $entry) {
    if ($entry['type'] != $menu) {
        continue;
    }

    $nopage = '';
    if (isset($entry['wrap']) && $entry['wrap'] == 0) {
        $nopage = '&nopage=1';
    }
    printf(
        "<li><a href='plugin.php?plugin=%s&page=%s%s'>%s</a></li>\n",
        htmlspecialchars($plugin, ENT_QUOTES, 'UTF-8'),
        htmlspecialchars($entry['page'], ENT_QUOTES, 'UTF-8'),
        $nopage,
        htmlspecialchars($entry['text'], ENT_QUOTES, 'UTF-8')
    );
}
?>
