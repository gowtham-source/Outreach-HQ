"""
Stealth JavaScript injection for PerimeterX/bot detection evasion.
Spoofs browser fingerprint to look like Chrome 144 on Windows 11.
"""


def get_stealth_js(timezone: str = 'Asia/Kolkata') -> str:
    """
    Generate comprehensive stealth JavaScript for PerimeterX evasion.
    
    This script spoofs:
    - navigator.webdriver (removes automation flag)
    - navigator.platform (Windows)
    - navigator.userAgentData (Chrome 144 brands)
    - WebGL renderer (NVIDIA GTX 1650)
    - Screen dimensions (1920x1080)
    - Timezone (matches proxy location)
    - Plugins and mimeTypes (Chrome defaults)
    
    Args:
        timezone: Target timezone for spoofing (should match proxy location)
        
    Returns:
        str: JavaScript code for stealth injection
    """
    return f"""
    // =========================================================================
    // STEALTH MODE - Chrome 144 on Windows 11
    // =========================================================================
    
    // Hide webdriver property - the #1 detection method
    try {{
        Object.defineProperty(navigator, 'webdriver', {{get: () => undefined, configurable: true}});
    }} catch(e) {{}}
    try {{
        delete navigator.__proto__.webdriver;
    }} catch(e) {{}}
    
    // Helper function to safely define properties (avoids redefine errors)
    const safeDefineProperty = (obj, prop, descriptor) => {{
        try {{
            descriptor.configurable = true;
            Object.defineProperty(obj, prop, descriptor);
        }} catch(e) {{}}
    }};
    
    // =========================================================================
    // NAVIGATOR SPOOFING
    // =========================================================================
    
    // Override platform to Windows
    safeDefineProperty(navigator, 'platform', {{get: () => 'Win32'}});
    
    // Override vendor
    safeDefineProperty(navigator, 'vendor', {{get: () => 'Google Inc.'}});
    
    // Override languages
    safeDefineProperty(navigator, 'languages', {{get: () => ['en-US', 'en']}});
    
    // Override hardwareConcurrency (typical desktop value)
    safeDefineProperty(navigator, 'hardwareConcurrency', {{get: () => 8}});
    
    // Override deviceMemory (typical desktop value)
    safeDefineProperty(navigator, 'deviceMemory', {{get: () => 8}});
    
    // Override maxTouchPoints (0 for non-touch Windows desktop)
    safeDefineProperty(navigator, 'maxTouchPoints', {{get: () => 0}});
    
    // =========================================================================
    // CHROME AUTOMATION CLEANUP
    // =========================================================================
    
    // Remove ChromeDriver-specific properties
    try {{ delete window.cdc_adoQpoasnfa76pfcZLmcfl_Array; }} catch(e) {{}}
    try {{ delete window.cdc_adoQpoasnfa76pfcZLmcfl_Promise; }} catch(e) {{}}
    try {{ delete window.cdc_adoQpoasnfa76pfcZLmcfl_Symbol; }} catch(e) {{}}
    
    // =========================================================================
    // PLUGINS AND MIMETYPES (Chrome defaults)
    // =========================================================================
    
    safeDefineProperty(navigator, 'plugins', {{
        get: () => {{
            const plugins = [
                {{name: 'Chrome PDF Plugin', filename: 'internal-pdf-viewer', description: 'Portable Document Format'}},
                {{name: 'Chrome PDF Viewer', filename: 'mhjfbmdgcfjbbpaeojofohoefgiehjai', description: ''}},
                {{name: 'Native Client', filename: 'internal-nacl-plugin', description: ''}}
            ];
            plugins.length = 3;
            return plugins;
        }}
    }});
    
    safeDefineProperty(navigator, 'mimeTypes', {{
        get: () => {{
            const mimeTypes = [
                {{type: 'application/pdf', suffixes: 'pdf', description: 'Portable Document Format'}},
                {{type: 'application/x-google-chrome-pdf', suffixes: 'pdf', description: 'Portable Document Format'}}
            ];
            mimeTypes.length = 2;
            return mimeTypes;
        }}
    }});
    
    // =========================================================================
    // PERMISSIONS API
    // =========================================================================
    
    if (window.navigator.permissions && window.navigator.permissions.query) {{
        const originalQuery = window.navigator.permissions.query;
        window.navigator.permissions.query = (parameters) => (
            parameters.name === 'notifications' ?
                Promise.resolve({{ state: Notification.permission }}) :
                originalQuery(parameters)
        );
    }}
    
    // =========================================================================
    // WEBGL SPOOFING (NVIDIA GTX 1650 - common gaming GPU)
    // =========================================================================
    
    if (typeof WebGLRenderingContext !== 'undefined') {{
        const getParameter = WebGLRenderingContext.prototype.getParameter;
        WebGLRenderingContext.prototype.getParameter = function(parameter) {{
            // UNMASKED_VENDOR_WEBGL
            if (parameter === 37445) {{
                return 'Google Inc. (NVIDIA)';
            }}
            // UNMASKED_RENDERER_WEBGL
            if (parameter === 37446) {{
                return 'ANGLE (NVIDIA, NVIDIA GeForce GTX 1650 Direct3D11 vs_5_0 ps_5_0, D3D11)';
            }}
            return getParameter.apply(this, arguments);
        }};
    }}
    
    // WebGL2 as well
    if (typeof WebGL2RenderingContext !== 'undefined') {{
        const getParameter2 = WebGL2RenderingContext.prototype.getParameter;
        WebGL2RenderingContext.prototype.getParameter = function(parameter) {{
            if (parameter === 37445) {{
                return 'Google Inc. (NVIDIA)';
            }}
            if (parameter === 37446) {{
                return 'ANGLE (NVIDIA, NVIDIA GeForce GTX 1650 Direct3D11 vs_5_0 ps_5_0, D3D11)';
            }}
            return getParameter2.apply(this, arguments);
        }};
    }}
    
    // =========================================================================
    // SCREEN DIMENSIONS (1920x1080 - most common resolution)
    // =========================================================================
    
    safeDefineProperty(screen, 'availWidth', {{get: () => 1920}});
    safeDefineProperty(screen, 'availHeight', {{get: () => 1040}});
    safeDefineProperty(screen, 'width', {{get: () => 1920}});
    safeDefineProperty(screen, 'height', {{get: () => 1080}});
    safeDefineProperty(screen, 'colorDepth', {{get: () => 24}});
    safeDefineProperty(screen, 'pixelDepth', {{get: () => 24}});
    
    // =========================================================================
    // WINDOW.CHROME OBJECT (required for Chrome detection)
    // =========================================================================
    
    window.chrome = {{
        runtime: {{}},
        loadTimes: function() {{}},
        csi: function() {{}},
        app: {{}}
    }};
    
    // =========================================================================
    // TIMEZONE SPOOFING - Critical for matching proxy location
    // =========================================================================
    
    const targetTimezone = '{timezone}';
    
    // Override Intl.DateTimeFormat
    const originalDateTimeFormat = Intl.DateTimeFormat;
    Intl.DateTimeFormat = function(locales, options) {{
        options = options || {{}};
        options.timeZone = options.timeZone || targetTimezone;
        return new originalDateTimeFormat(locales, options);
    }};
    Intl.DateTimeFormat.prototype = originalDateTimeFormat.prototype;
    
    // Override Date.getTimezoneOffset
    const originalGetTimezoneOffset = Date.prototype.getTimezoneOffset;
    Date.prototype.getTimezoneOffset = function() {{
        const offsets = {{
            'Asia/Kolkata': -330,      // India (UTC+5:30)
            'America/New_York': 300,   // US East (UTC-5)
            'America/Los_Angeles': 480, // US West (UTC-8)
            'Europe/London': 0,        // UK (UTC+0)
            'Europe/Berlin': -60,      // Germany (UTC+1)
            'Europe/Paris': -60,       // France (UTC+1)
            'Australia/Sydney': -660,  // Australia (UTC+11)
            'America/Toronto': 300,    // Canada East (UTC-5)
            'Asia/Singapore': -480     // Singapore (UTC+8)
        }};
        return offsets[targetTimezone] || originalGetTimezoneOffset.call(this);
    }};
    
    // =========================================================================
    // WINDOW DIMENSIONS
    // =========================================================================
    
    safeDefineProperty(window, 'outerWidth', {{get: () => 1920}});
    safeDefineProperty(window, 'outerHeight', {{get: () => 1040}});
    safeDefineProperty(window, 'innerWidth', {{get: () => 1903}});
    safeDefineProperty(window, 'innerHeight', {{get: () => 969}});
    
    // =========================================================================
    // DOCUMENT VISIBILITY (always visible)
    // =========================================================================
    
    safeDefineProperty(document, 'hidden', {{get: () => false}});
    safeDefineProperty(document, 'visibilityState', {{get: () => 'visible'}});
    
    // =========================================================================
    // HISTORY LENGTH (random realistic value)
    // =========================================================================
    
    safeDefineProperty(history, 'length', {{get: () => Math.floor(Math.random() * 5) + 2}});
    
    // =========================================================================
    // USER AGENT DATA (Chrome 144 - latest stable)
    // =========================================================================
    
    if (navigator.userAgentData) {{
        safeDefineProperty(navigator, 'userAgentData', {{
            get: () => ({{
                brands: [
                    {{brand: 'Not(A:Brand', version: '8'}},
                    {{brand: 'Chromium', version: '144'}},
                    {{brand: 'Google Chrome', version: '144'}}
                ],
                mobile: false,
                platform: 'Windows',
                getHighEntropyValues: async (hints) => ({{
                    architecture: 'x86',
                    bitness: '64',
                    brands: [
                        {{brand: 'Not(A:Brand', version: '8'}},
                        {{brand: 'Chromium', version: '144'}},
                        {{brand: 'Google Chrome', version: '144'}}
                    ],
                    fullVersionList: [
                        {{brand: 'Not(A:Brand', version: '8.0.0.0'}},
                        {{brand: 'Chromium', version: '144.0.7559.60'}},
                        {{brand: 'Google Chrome', version: '144.0.7559.60'}}
                    ],
                    mobile: false,
                    model: '',
                    platform: 'Windows',
                    platformVersion: '15.0.0',
                    uaFullVersion: '144.0.7559.60'
                }})
            }})
        }});
    }}
    
    // =========================================================================
    // HEADLESS DETECTION EVASION
    // =========================================================================
    
    // Override navigator.webdriver more aggressively
    Object.defineProperty(navigator, 'webdriver', {{
        get: () => undefined,
        configurable: true
    }});
    
    // Remove headless indicators from user agent
    if (navigator.userAgent.includes('HeadlessChrome')) {{
        safeDefineProperty(navigator, 'userAgent', {{
            get: () => navigator.userAgent.replace('HeadlessChrome', 'Chrome')
        }});
    }}
    
    // Override connection type (headless often has different values)
    if (navigator.connection) {{
        safeDefineProperty(navigator.connection, 'rtt', {{get: () => 50}});
        safeDefineProperty(navigator.connection, 'downlink', {{get: () => 10}});
        safeDefineProperty(navigator.connection, 'effectiveType', {{get: () => '4g'}});
        safeDefineProperty(navigator.connection, 'saveData', {{get: () => false}});
    }}
    
    // Override Notification permission (headless doesn't support notifications)
    if (typeof Notification !== 'undefined') {{
        safeDefineProperty(Notification, 'permission', {{get: () => 'default'}});
    }}
    
    // Override battery API (headless often lacks this)
    if (!navigator.getBattery) {{
        navigator.getBattery = () => Promise.resolve({{
            charging: true,
            chargingTime: 0,
            dischargingTime: Infinity,
            level: 1,
            addEventListener: () => {{}},
            removeEventListener: () => {{}}
        }});
    }}
    
    // Override media devices (headless has no real devices)
    if (navigator.mediaDevices && navigator.mediaDevices.enumerateDevices) {{
        const originalEnumerateDevices = navigator.mediaDevices.enumerateDevices.bind(navigator.mediaDevices);
        navigator.mediaDevices.enumerateDevices = async () => {{
            const devices = await originalEnumerateDevices();
            if (devices.length === 0) {{
                return [
                    {{deviceId: 'default', kind: 'audioinput', label: 'Default', groupId: 'default'}},
                    {{deviceId: 'default', kind: 'audiooutput', label: 'Default', groupId: 'default'}},
                    {{deviceId: 'default', kind: 'videoinput', label: 'Default', groupId: 'default'}}
                ];
            }}
            return devices;
        }};
    }}
    
    // Override speechSynthesis (headless has no voices)
    if (window.speechSynthesis) {{
        const originalGetVoices = window.speechSynthesis.getVoices.bind(window.speechSynthesis);
        window.speechSynthesis.getVoices = () => {{
            const voices = originalGetVoices();
            if (voices.length === 0) {{
                return [{{
                    voiceURI: 'Microsoft David Desktop - English (United States)',
                    name: 'Microsoft David Desktop - English (United States)',
                    lang: 'en-US',
                    localService: true,
                    default: true
                }}];
            }}
            return voices;
        }};
    }}
    
    // Override canvas fingerprint (make it consistent)
    const originalToDataURL = HTMLCanvasElement.prototype.toDataURL;
    HTMLCanvasElement.prototype.toDataURL = function(type) {{
        if (type === 'image/png' || type === undefined) {{
            // Add slight noise to canvas to avoid fingerprint detection
            const ctx = this.getContext('2d');
            if (ctx) {{
                const imageData = ctx.getImageData(0, 0, this.width, this.height);
                for (let i = 0; i < imageData.data.length; i += 4) {{
                    // Add very slight random noise (imperceptible)
                    imageData.data[i] = Math.max(0, Math.min(255, imageData.data[i] + (Math.random() - 0.5)));
                }}
                ctx.putImageData(imageData, 0, 0);
            }}
        }}
        return originalToDataURL.apply(this, arguments);
    }};
    
    console.log('🛡️ Stealth mode activated - Chrome 144 on Windows 11 (headless evasion enabled)');
    """
