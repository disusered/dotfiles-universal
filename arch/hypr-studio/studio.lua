local STUDIO_OUTPUT = "studio-2x"
local STUDIO_BIN = (os.getenv("HOME") or "") .. "/.local/bin/hypr-studio"
local hs = require("hyprsplit")

local function find_physical_monitor()
    local monitors = hl.get_monitors()
    for _, m in ipairs(monitors) do
        if m ~= nil and m.name ~= STUDIO_OUTPUT and not m.is_mirror and m.id ~= -1 then
            return m
        end
    end
    return nil
end

local function bail_to_physical()
    local physical = find_physical_monitor()
    if physical == nil then
        return nil
    end
    local scale = (physical.scale and physical.scale > 0) and physical.scale or 1
    local cx = math.floor(physical.x + (physical.width / scale) / 2)
    local cy = math.floor(physical.y + (physical.height / scale) / 2)
    hl.dispatch(hl.dsp.focus({ monitor = physical.name }))
    hl.dispatch(hl.dsp.cursor.move({ x = cx, y = cy }))
    return physical
end

local function rescue_studio_windows()
    local physical = find_physical_monitor()
    if physical == nil then
        return
    end
    local dest_ws = (physical.active_workspace and physical.active_workspace.id) or 1
    local studio = hl.get_monitor(STUDIO_OUTPUT)
    for _, w in ipairs(hl.get_windows()) do
        local on_studio = (studio ~= nil and w.monitor ~= nil and w.monitor.id == studio.id)
        local has_tag = false
        if type(w.tags) == "table" then
            for _, t in ipairs(w.tags) do
                if t == "hypr-studio" then
                    has_tag = true
                    break
                end
            end
        end
        if on_studio or has_tag then
            local target = "address:" .. w.address
            hl.dispatch(hl.dsp.window.tag({ tag = "-hypr-studio", window = target }))
            hl.dispatch(hl.dsp.window.move({ workspace = dest_ws, follow = false, window = target }))
        end
    end
    bail_to_physical()
    hl.exec_cmd("app2unit -- " .. STUDIO_BIN .. " rescue --notify")
end

hl.window_rule({
    name = "hypr-studio-solid",
    match = { tag = "hypr-studio" },
    opaque = true,
    force_rgbx = true,
    border_size = 1,
    rounding = 12,
})

for workspace = 1, 6 do
    local focus_ws = hs.dsp.focus({ workspace = workspace })
    local move_ws = hs.dsp.window.move({ workspace = workspace, follow = true })

    hl.unbind("SUPER + " .. workspace)
    hl.bind("SUPER + " .. workspace, function()
        local active = hl.get_active_monitor()
        if active ~= nil and active.name == STUDIO_OUTPUT then
            bail_to_physical()
        end
        focus_ws()
    end)

    hl.unbind("SUPER + SHIFT + " .. workspace)
    hl.bind("SUPER + SHIFT + " .. workspace, function()
        local active = hl.get_active_monitor()
        if active ~= nil and active.name == STUDIO_OUTPUT then
            local win = hl.get_active_window()
            local physical = find_physical_monitor()
            if win ~= nil and physical ~= nil then
                local target = "address:" .. win.address
                hl.dispatch(hl.dsp.window.tag({ tag = "-hypr-studio", window = target }))
                hl.dispatch(hl.dsp.window.move({ workspace = workspace, follow = false, window = target }))
            end
            bail_to_physical()
            focus_ws()
            return
        end
        move_ws()
    end)
end

hl.bind("SUPER + ALT + Escape", function()
    local physical = bail_to_physical()
    if physical ~= nil then
        hl.exec_cmd('notify-send "Hypr Studio" "Returned focus to ' .. physical.name .. '"')
    end
end, { locked = true })

hl.bind("SUPER + ALT + S", hl.dsp.exec_cmd("app2unit -- " .. STUDIO_BIN .. " send --notify"))
hl.bind("SUPER + ALT + R", rescue_studio_windows, { locked = true })
hl.bind("SUPER + ALT + C", hl.dsp.exec_cmd("app2unit -- " .. STUDIO_BIN .. " shot --window auto --pad 40 --copy --notify"))
