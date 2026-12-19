import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

const GUI = '/usr/local/bin/gaokun3-reboot-tranquilos-gui';
const ACTIONS = [
    { label: 'Reboot to TranquilOS (NVMe)…', entry: 'tranquilos.conf' },
    { label: 'Reboot to TranquilOS (USB)…', entry: 'tranquilos-usb.conf' },
];

export default class RebootTranquilosExtension {
    constructor(metadata) {
        this._uuid = metadata.uuid;
    }

    enable() {
        this._items = [];
        this._menu = null;
        this._openId = 0;
        this._retryId = 0;
        this._tries = 0;
        if (!this._inject()) {
            this._retryId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 1, () => {
                this._tries++;
                if (this._inject() || this._tries >= 60) {
                    this._retryId = 0;
                    return GLib.SOURCE_REMOVE;
                }
                return GLib.SOURCE_CONTINUE;
            });
        }
    }

    disable() {
        if (this._retryId) {
            GLib.source_remove(this._retryId);
            this._retryId = 0;
        }
        if (this._menu && this._openId)
            this._menu.disconnect(this._openId);
        this._openId = 0;
        for (const item of this._items)
            item.destroy();
        this._items = [];
        this._menu = null;
    }

    _findPowerMenu() {
        const quickSettings = Main.panel.statusArea.quickSettings;
        const system = quickSettings && quickSettings._system;
        if (system && system.quickSettingsItems) {
            for (const item of system.quickSettingsItems) {
                if (item.menu && item.reactive === false)
                    return item.menu;
            }
        }
        for (const indicator of Object.values(Main.panel.statusArea)) {
            const items = indicator.quickSettingsItems;
            if (!items)
                continue;
            for (const item of items) {
                if (item.menu && item.reactive === false)
                    return item.menu;
            }
        }
        return null;
    }

    _inject() {
        const menu = this._findPowerMenu();
        if (!menu)
            return false;
        this._menu = menu;
        this._openId = menu.connect('open', () => this._ensureItems());
        this._ensureItems();
        return true;
    }

    _ensureItems() {
        if (this._items.length)
            return;
        const menu = this._menu;
        for (const action of ACTIONS) {
            const item = new PopupMenu.PopupMenuItem(action.label);
            item.connect('activate', () => {
                Main.panel.closeQuickSettings();
                try {
                    GLib.spawn_command_line_async(`${GUI} --entry ${action.entry}`);
                } catch (e) {
                    logError(e, 'reboot-tranquilos: failed to launch dialog');
                }
            });
            item.connect('destroy', () => {
                this._items = this._items.filter(i => i !== item);
            });
            const boxes = menu.box.get_children();
            let position = boxes.length;
            for (let i = 0; i < boxes.length; i++) {
                if (boxes[i] instanceof PopupMenu.PopupSeparatorMenuItem) {
                    position = i;
                    break;
                }
            }
            menu.addMenuItem(item, position);
            this._items.push(item);
        }
    }
}
