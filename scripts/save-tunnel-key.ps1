param([switch]$SelfTest)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$directory = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'SamSupervisor'

function Save-SamRuntimeKey([string]$Value, [string]$FileName) {
    $script:stage = 'Validating input'
    $value = $Value.Trim()
    if ($value.Length -lt 20 -or $value -match '\s') {
        throw 'Paste one complete key without spaces.'
    }
    $script:stage = 'Creating the local user folder'
    [void][IO.Directory]::CreateDirectory($directory)
    $dest = Join-Path $directory $FileName
    $temp = Join-Path $directory ([IO.Path]::GetRandomFileName())
    $script:stage = 'Encrypting with Windows DPAPI'
    $secure = ConvertTo-SecureString -String $value -AsPlainText -Force
    try {
        $cipher = ConvertFrom-SecureString -SecureString $secure
        $script:stage = 'Writing the encrypted file'
        [IO.File]::WriteAllText($temp, $cipher, [Text.Encoding]::ASCII)
        $script:stage = 'Checking decryption'
        $decoded = ConvertTo-SecureString -String ([IO.File]::ReadAllText($temp))
        try {
            if ([Net.NetworkCredential]::new('', $decoded).Password -cne $value) {
                throw 'Round-trip check failed.'
            }
        } finally { $decoded.Dispose() }
        $script:stage = 'Saving the verified file'
        if ([IO.File]::Exists($dest)) {
            [IO.File]::Replace($temp, $dest, $null)
        } else {
            [IO.File]::Move($temp, $dest)
        }
    } finally {
        $secure.Dispose()
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
}

if ($SelfTest) {
    $testFile = [IO.Path]::GetRandomFileName()
    Save-SamRuntimeKey ('test-' + [guid]::NewGuid().ToString()) $testFile
    [IO.File]::Delete((Join-Path $directory $testFile))
    Write-Output 'Windows user encryption and disk round-trip passed.'
    return
}

$form = New-Object Windows.Forms.Form
$form.Text = 'Sam - Windows sign-in'
$form.Width = 520
$form.Height = 190
$form.StartPosition = 'CenterScreen'
$label = New-Object Windows.Forms.Label
$label.SetBounds(15,15,460,40)
$label.Text = 'Paste the restricted OpenAI tunnel runtime key. Windows will encrypt it for this user.'
$inputBox = New-Object Windows.Forms.TextBox
$inputBox.SetBounds(15,58,465,26)
$inputBox.UseSystemPasswordChar = $true
$button = New-Object Windows.Forms.Button
$button.SetBounds(300,96,180,30)
$button.Text = 'Save and verify'
$form.AcceptButton = $button
$form.Controls.AddRange(@($label,$inputBox,$button))
$button.Add_Click({
    try {
        Save-SamRuntimeKey $inputBox.Text 'runtime.dpapi'
        $inputBox.Clear()
        [void][Windows.Forms.MessageBox]::Show('Encryption and decryption verified. Saved for Windows sign-in.', 'Sam')
        $form.Close()
    } catch {
        $detail = $_.Exception.GetBaseException()
        $message = "$script:stage failed. " + $detail.GetType().Name + ' (' + $detail.HResult + ')'
        if ($script:stage -eq 'Validating input') { $message = 'Paste one complete key without spaces.' }
        [void][Windows.Forms.MessageBox]::Show($message, 'Sam setup error')
    }
})
try { [void]$form.ShowDialog() } finally { $form.Dispose() }
