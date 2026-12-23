# Inventory is local only. A session tries direct wired links one at a time.
param([guid]$Adapter, [string]$Session, [int]$OwnerId)
$ErrorActionPreference = 'Stop'
$target = '192.168.1.5'
$prefix = "$target/32"

function Get-RailInterface {
    $interfaces = @(Get-NetIPInterface -AddressFamily IPv4 | Where-Object ConnectionState -eq 'Connected')
    $addresses = @(Get-NetIPAddress -AddressFamily IPv4)
    $routes = @(Get-NetRoute -AddressFamily IPv4)
    # Windows can keep inactive routes after a dock is unplugged.
    $hosts = @($routes | Where-Object {
        $_.DestinationPrefix -eq $prefix -and $_.InterfaceIndex -in $interfaces.InterfaceIndex
    })
    $path = @(Find-NetRoute -RemoteIPAddress $target -ErrorAction SilentlyContinue)
    $source = $path | Where-Object IPAddress
    $route = $path | Where-Object DestinationPrefix
    foreach ($nic in Get-NetAdapter -Physical) {
        if ($nic.Status -ne 'Up' -or $nic.InterfaceType -ne 6 -or $nic.Virtual -or
            $nic.NdisPhysicalMedium -in 1, 8, 9) { continue }
        $index = $nic.ifIndex
        $ipv4 = $interfaces | Where-Object InterfaceIndex -eq $index
        $local = @($addresses | Where-Object InterfaceIndex -eq $index)
        $gateway = $routes | Where-Object { $_.InterfaceIndex -eq $index -and $_.DestinationPrefix -eq '0.0.0.0/0' }
        $usable = @($local | Where-Object { $_.IPAddress -like '192.168.1.*' -and
            $_.IPAddress -notin '192.168.1.0','192.168.1.255' -and
            $_.AddressState -eq 'Preferred' -and !$_.SkipAsSource })
        $ip = ''
        $issue = ''
        if (!$ipv4) { $issue = 'ipv4' }
        elseif ($target -in $addresses.IPAddress) { $issue = 'local' }
        elseif ($gateway) { $issue = 'occupied' }
        elseif ($hosts.Count -and ($hosts.Count -ne 1 -or $hosts[0].InterfaceIndex -ne $index -or
                $hosts[0].NextHop -ne '0.0.0.0')) { $issue = 'route' }
        elseif ($hosts.Count -and $source.InterfaceIndex -eq $index -and
                $source.IPAddress -in $usable.IPAddress -and $route.DestinationPrefix -eq $prefix) {
            $ip = $source.IPAddress
        }
        elseif (!$usable.Count -and ($local | Where-Object IPAddress -NotLike '169.254.*')) { $issue = 'occupied' }
        elseif (!$usable.Count -and !$ipv4.DadTransmits) { $issue = 'dad' }
        [pscustomobject]@{
            guid = [string]$nic.InterfaceGuid
            index = $index
            name = $nic.Name
            description = $nic.InterfaceDescription
            speed = $nic.LinkSpeed
            addresses = ($local.IPAddress -join ', ')
            source = $ip
            issue = $issue
            has_ip = [bool]$usable.Count
            pinned = [bool]$hosts.Count
        }
    }
}

$cards = @(Get-RailInterface)
if (!$Session) {
    [Console]::OutputEncoding = [Text.Encoding]::UTF8
    ConvertTo-Json -InputObject $cards -Compress
    return
}

# No target or arbitrary command is accepted from the GUI.
$owner = Get-Process -Id $OwnerId
$null = $owner.Handle
$stop = [Threading.EventWaitHandle]::OpenExisting($Session + 'Stop')
$ready = [Threading.EventWaitHandle]::OpenExisting($Session + 'Ready')
$retry = [Threading.EventWaitHandle]::OpenExisting($Session + 'Retry')
Add-Type -Namespace Rail -Name Address -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("iphlpapi.dll")]
public static extern uint AddIPAddress(uint address, uint mask, uint index, out uint context, out uint instance);
[System.Runtime.InteropServices.DllImport("iphlpapi.dll")]
public static extern uint DeleteIPAddress(uint context);
'@

function Test-SameAdapter($Card) {
    $nic = Get-NetAdapter -InterfaceIndex $Card.index -ErrorAction SilentlyContinue
    $nic -and [guid]$nic.InterfaceGuid -eq [guid]$Card.guid
}

function Invoke-RailCandidate($Card) {
    $index = $Card.index
    $ownedRoute = $null
    $ownedIP = $null
    [uint32]$context = 0
    [uint32]$instance = 0
    try {
        if (!$Card.has_ip) {
            $used = @(Get-NetIPAddress -AddressFamily IPv4).IPAddress
            foreach ($suffix in 99..95) {
                $ip = "192.168.1.$suffix"
                if ($ip -in $used) { continue }
                if ($stop.WaitOne(0) -or $owner.HasExited) { return 0 }
                if (!(Test-SameAdapter $Card)) { return 21 }
                $value = [BitConverter]::ToUInt32(([ipaddress]$ip).GetAddressBytes(), 0)
                $err = [Rail.Address]::AddIPAddress($value, [uint32]::MaxValue, $index, [ref]$context, [ref]$instance)
                if ($err) { return 22 }
                $ownedIP = $ip
                $deadline = [datetime]::UtcNow.AddSeconds(12)
                do {
                    if ($stop.WaitOne(250) -or $owner.HasExited) { return 0 }
                    $entry = Get-NetIPAddress -InterfaceIndex $index -IPAddress $ip -ErrorAction SilentlyContinue
                    if ($entry.AddressState -in 'Preferred','Duplicate') { break }
                } while ([datetime]::UtcNow -lt $deadline)
                if ($entry.AddressState -eq 'Preferred') { break }
                if ($entry.AddressState -ne 'Duplicate') { return 23 }
                if ([Rail.Address]::DeleteIPAddress($context)) { return 24 }
                $ownedIP = $null
            }
            if (!$ownedIP) { return 25 }
        }
        if (!(Test-SameAdapter $Card)) { return 21 }
        if (!$Card.pinned) {
            $ownedRoute = New-NetRoute -DestinationPrefix $prefix -InterfaceIndex $index -NextHop '0.0.0.0' -RouteMetric 5 -PolicyStore ActiveStore
        }
        $current = Get-RailInterface | Where-Object guid -eq $Card.guid
        if (!$current.source -or $current.index -ne $index -or ($ownedIP -and $current.source -ne $ownedIP)) { return 21 }
        # Only Python reads the PLC, under the same lock as the control UI.
        $null = $ready.Set()
        while (!$stop.WaitOne(250) -and !$owner.HasExited) {
            if ($retry.WaitOne(0)) { return 26 }
        }
        return 0
    } finally {
        if (($ownedRoute -or $ownedIP) -and (Test-SameAdapter $Card)) {
            try {
                if ($ownedRoute) {
                    $existing = Get-NetRoute -AddressFamily IPv4 -PolicyStore ActiveStore |
                        Where-Object { $_.InterfaceIndex -eq $index -and $_.DestinationPrefix -eq $prefix -and $_.NextHop -eq '0.0.0.0' -and $_.RouteMetric -eq 5 }
                    if ($existing) {
                        $persistent = Get-NetRoute -InterfaceIndex $index -DestinationPrefix $prefix -PolicyStore PersistentStore -ErrorAction SilentlyContinue
                        if ($persistent) { exit 24 }
                        $existing | Remove-NetRoute -Confirm:$false
                    }
                }
            } finally {
                if ($ownedIP -and (Get-NetIPAddress -InterfaceIndex $index -IPAddress $ownedIP -PrefixLength 32 -ErrorAction SilentlyContinue)) {
                    if (Get-NetIPAddress -InterfaceIndex $index -IPAddress $ownedIP -PolicyStore PersistentStore -ErrorAction SilentlyContinue) { exit 24 }
                    if ([Rail.Address]::DeleteIPAddress($context)) { exit 24 }
                }
            }
        }
    }
}

$code = 21
foreach ($candidate in ($cards | Sort-Object has_ip -Descending)) {
    if ($Adapter -ne [guid]::Empty -and [guid]$candidate.guid -ne $Adapter) { continue }
    if ($stop.WaitOne(0) -or $owner.HasExited) { exit 0 }
    $card = Get-RailInterface | Where-Object guid -eq $candidate.guid
    if (!$card -or $card.issue -or $card.source) { continue }
    $code = Invoke-RailCandidate $card
    if ($code -in 0,24) { break }
}
exit $code
