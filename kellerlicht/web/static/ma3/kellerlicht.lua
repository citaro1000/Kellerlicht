-- KellerLicht: überträgt den Patch und den aktuellen Data Pool von grandMA3 an KellerLicht.
-- KellerLicht liefert dieses Plugin im Show-Fenster aus und trägt dabei seine Adresse ein.
-- Die Show in grandMA3 wird nur gelesen, nicht verändert.

local ADDRESS = "@ADDRESS@"
local TITLE = "An KellerLicht senden"
local FILE = "kellerlicht_transfer"
local VARIABLE = "KellerLichtAddress"

local function readable(path)
    local f = io.open(path, "rb")
    if not f then return nil end
    local size = f:seek("end")
    f:close()
    return size
end

local function enum_path(name)
    local ok, path = pcall(function() return GetPath(Enums.PathType[name]) end)
    if ok and type(path) == "string" and path ~= "" then return path end
    return nil
end

local function show_name()
    local ok, name = pcall(function() return Root().ManetSocket.Showfile end)
    if ok and type(name) == "string" and name ~= "" then return (name:gsub("%.show$", "")) end
    name = TextInput("Name der Show in KellerLicht", "grandMA3")
    return name and name ~= "" and name or nil
end

-- Wartet, bis eine der Dateien fertig geschrieben ist.
local function wait_for(candidates, seconds)
    local last, last_size
    for _ = 1, seconds * 2 do
        for _, path in ipairs(candidates) do
            local size = readable(path)
            if size and size > 0 then
                if path == last and size == last_size then return path end
                last, last_size = path, size
                break
            end
        end
        coroutine.yield(0.5)
    end
    return nil
end

local function export_pool(folder)
    local candidates = { folder .. "/" .. FILE .. ".xml", folder .. "/" .. FILE .. ".xml.xml" }
    for _, path in ipairs(candidates) do os.remove(path) end
    local ok, done = pcall(function() return DataPool():Export(folder, FILE .. ".xml") end)
    if not ok or done == false then return nil end
    return wait_for(candidates, 10)
end

local function export_patch(folder)
    local library = folder:gsub("\\", "/"):match("^(.*gma3_library)")
    local candidates = {}
    for _, name in ipairs({ "UserMVR", "UserMvr", "MVR", "Mvr" }) do
        local path = enum_path(name)
        if path then candidates[#candidates + 1] = path .. "/" .. FILE .. ".mvr" end
    end
    if library then candidates[#candidates + 1] = library .. "/mvr/" .. FILE .. ".mvr" end
    for _, path in ipairs(candidates) do os.remove(path) end
    Cmd('Export Stage /File "' .. FILE .. '" /MVR')
    return wait_for(candidates, 30)
end

local function urlencode(text)
    return (text:gsub("[^%w%-_%.~]", function(c) return string.format("%%%02X", c:byte()) end))
end

-- Kleiner HTTP-POST, damit nur das Modul "socket" gebraucht wird.
local function post(host, port, target, path)
    local socket = require("socket")
    local file, size
    if path then
        size = readable(path)
        file = size and io.open(path, "rb")
        if not file then return false, "Datei nicht lesbar: " .. path end
    end
    local conn = socket.tcp()
    conn:settimeout(5)
    local ok, err = conn:connect(host, port)
    if not ok then
        if file then file:close() end
        conn:close()
        return false, "KellerLicht ist unter " .. host .. ":" .. port .. " nicht erreichbar (" .. tostring(err) .. ")"
    end
    conn:settimeout(300)
    ok, err = conn:send("POST " .. target .. " HTTP/1.1\r\nHost: " .. host .. ":" .. port ..
        "\r\nContent-Type: application/octet-stream\r\nContent-Length: " .. (size or 0) ..
        "\r\nConnection: close\r\n\r\n")
    while ok and file do
        local chunk = file:read(65536)
        if not chunk then break end
        ok, err = conn:send(chunk)
    end
    if file then file:close() end
    -- Auch nach einem Sendefehler lesen: KellerLicht lehnt zu große Dateien vorzeitig ab
    local answer, _, partial = conn:receive("*a")
    conn:close()
    answer = answer or partial or ""
    local status = tonumber(answer:match("^HTTP/%d%.%d (%d+)"))
    local text = answer:match('"msg": "(.-)"') or ""
    text = text:gsub("\\u(%x%x%x%x)", function(hex) return utf8.char(tonumber(hex, 16)) end)
    if status == 404 then text = "Diese KellerLicht-Version kann das noch nicht, bitte dort aktualisieren" end
    if text == "" and status ~= 200 then text = "Übertragung abgebrochen (" .. tostring(err or status) .. ")" end
    return status == 200, text
end

local function message(text)
    MessageBox({ title = TITLE, message = text, commands = { { value = 1, name = "OK" } } })
end

local function run(progress)
    local saved = GetVar(UserVars(), VARIABLE)
    local input = TextInput("Adresse von KellerLicht, z. B. 192.168.1.20", saved or ADDRESS)
    if not input or input == "" then return nil end
    local address = input:gsub("^%s*https?://", ""):gsub("/.*$", ""):gsub("%s", "")
    local host, port = address:match("^([^:]+):(%d+)$")
    host, port = host or address, tonumber(port) or 8080
    SetVar(UserVars(), VARIABLE, address)

    local show = show_name()
    if not show then return nil end
    local folder = enum_path("UserSequences")
    if not folder then return "Der Export-Ordner von grandMA3 wurde nicht gefunden" end

    progress(1, "Data Pool exportieren")
    local xml = export_pool(folder)
    if not xml then return "Der Data Pool ließ sich nicht exportieren. Es wurde nichts übertragen." end
    progress(2, "Patch exportieren")
    local mvr = export_patch(folder)

    progress(3, "An KellerLicht senden")
    local query = "?show=" .. urlencode(show)
    local ok, text = post(host, port, "/api/ma3/file" .. query .. "&kind=xml&first=1", xml)
    if ok and mvr then ok, text = post(host, port, "/api/ma3/file" .. query .. "&kind=mvr", mvr) end
    if ok then
        progress(4, "KellerLicht übernimmt die Show")
        ok, text = post(host, port, "/api/ma3/finish" .. query)
    end
    local files = "\n\nExportierte Dateien:\n" .. xml .. "\n" .. (mvr or "")
    if not ok then return text .. files .. "\n\nSie lassen sich auch im Show-Fenster von KellerLicht auswählen." end
    if not mvr then
        text = text .. "\n\nDer Patch wurde nicht übertragen. Bitte im Patch-Menü als MVR exportieren " ..
            "und im Show-Fenster von KellerLicht auswählen."
    end
    return text
end

local function main()
    local bar = StartProgress(TITLE)
    SetProgressRange(bar, 0, 4)
    local ok, text = pcall(run, function(step, label)
        SetProgress(bar, step)
        SetProgressText(bar, label)
        coroutine.yield(0.1)
    end)
    StopProgress(bar)
    if not ok then text = "Fehler im Plugin: " .. tostring(text) end
    if text then
        Printf(TITLE .. ": " .. text)
        message(text)
    end
end

return main
