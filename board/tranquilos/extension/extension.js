import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

const GUI = '/usr/local/bin/gaokun3-reboot-tranquilos-gui';
const LABEL = 'Reboot to TranquilOS…';

export default class RebootTranquilosExtension {
    constructor(metadata) {
        this._uuid = metadata.uuid;
    }

    enable() {
        this._item = null;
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
        if (this._item)
            this._item.destroy();
        this._item = null;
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
        this._openId = menu.connect('open', () => this._ensureItem());
        this._ensureItem();
        return true;
    }

    _ensureItem() {
        if (this._item)
            return;
        const menu = this._menu;
        const item = new PopupMenu.PopupMenuItem(LABEL);
        item.connect('activate', () => {
            Main.panel.closeQuickSettings();
            try {
                GLib.spawn_command_line_async(GUI);
            } catch (e) {
                logError(e, 'reboot-tranquilos: failed to launch dialog');
            }
        });
        item.connect('destroy', () => {
            if (this._item === item)
                this._item = null;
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
        this._item = item;
    }
}
