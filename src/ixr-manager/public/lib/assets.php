<?php
declare(strict_types=1);

function ixr_asset_url(string $name): string
{
    static $versions = [];
    if (!isset($versions[$name])) {
        $path = dirname(__DIR__) . '/assets/' . $name;
        $versions[$name] = substr((string)hash_file('sha256', $path), 0, 16);
    }
    return '/assets/' . $name . '?v=' . $versions[$name];
}
