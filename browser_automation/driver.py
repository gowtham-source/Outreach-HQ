"""
Stealth Chrome Driver with Selenium-Wire Support

This module provides a Chrome WebDriver with:
- Selenium-wire for proxy authentication (future implementation)
- Advanced JavaScript stealth injection for PerimeterX/bot detection evasion
- Windows browser fingerprint spoofing (Chrome 144)
- Request header management
"""

import os
import re
import time
import uuid
import logging
import tempfile
from typing import Optional, Dict, Any

# Suppress selenium-wire verbose logging BEFORE importing
logging.getLogger('seleniumwire').setLevel(logging.WARNING)
logging.getLogger('seleniumwire.handler').setLevel(logging.WARNING)
logging.getLogger('seleniumwire.server').setLevel(logging.WARNING)
logging.getLogger('hpack').setLevel(logging.WARNING)
logging.getLogger('urllib3').setLevel(logging.WARNING)

from seleniumwire import webdriver as wire_webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

from .stealth_js import get_stealth_js

logger = logging.getLogger(__name__)


class StealthDriver:
    """
    Stealth Chrome WebDriver wrapper with anti-detection features.
    """
    
    # Windows Chrome 144 User-Agent
    USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36'
    
    # Timezone mapping for different locations
    TIMEZONE_MAP = {
        'IN': 'Asia/Kolkata',
        'US': 'America/New_York',
        'UK': 'Europe/London',
        'GB': 'Europe/London',
        'DE': 'Europe/Berlin',
        'FR': 'Europe/Paris',
        'AU': 'Australia/Sydney',
        'CA': 'America/Toronto',
        'SG': 'Asia/Singapore',
    }
    
    def __init__(
        self,
        headless: bool = False,
        location: str = 'IN',
        proxy_config: Optional[Dict[str, Any]] = None
    ):
        """
        Initialize the stealth driver.
        
        Args:
            headless: Whether to run in headless mode
            location: Country code for timezone spoofing
            proxy_config: Optional proxy configuration (for future use)
        """
        self.headless = headless
        self.location = location
        self.proxy_config = proxy_config
        self.driver: Optional[wire_webdriver.Chrome] = None
        self.profile_dir: Optional[str] = None
        
        # Generate unique session ID
        self.session_id = str(uuid.uuid4())[:8]
        self.timestamp = int(time.time())
        
    def _create_request_interceptor(self):
        """
        Create request interceptor for realistic Chrome 144 browser headers.
        """
        def interceptor(request):
            # Standard Accept headers
            request.headers['Accept'] = 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7'
            request.headers['Accept-Language'] = 'en-US,en;q=0.9'
            request.headers['Accept-Encoding'] = 'gzip, deflate, br, zstd'
            request.headers['Cache-Control'] = 'max-age=0'
            
            # Chrome 144 Client Hints (Sec-Ch-Ua headers)
            request.headers['Sec-Ch-Ua'] = '"Not(A:Brand";v="8", "Chromium";v="144", "Google Chrome";v="144"'
            request.headers['Sec-Ch-Ua-Mobile'] = '?0'
            request.headers['Sec-Ch-Ua-Platform'] = '"Windows"'
            
            # Fetch Metadata headers
            request.headers['Sec-Fetch-Dest'] = 'document'
            request.headers['Sec-Fetch-Mode'] = 'navigate'
            request.headers['Sec-Fetch-Site'] = 'same-origin'
            request.headers['Sec-Fetch-User'] = '?1'
            
            # Other standard headers
            request.headers['Upgrade-Insecure-Requests'] = '1'
            request.headers['Priority'] = 'u=0, i'
            
            # Remove automation indicators
            if 'X-Requested-With' in request.headers:
                del request.headers['X-Requested-With']
        
        return interceptor
    
    def _get_chrome_options(self) -> Options:
        """
        Configure Chrome options with anti-detection settings.
        """
        chrome_options = Options()
        
        # Headless mode
        if self.headless:
            chrome_options.add_argument("--headless=new")
            chrome_options.add_argument("--window-size=1920,1080")
        else:
            chrome_options.add_argument("--start-maximized")
        
        # Essential options
        chrome_options.add_argument('--no-sandbox')
        chrome_options.add_argument('--disable-dev-shm-usage')
        chrome_options.add_argument('--disable-gpu')
        
        # Use fresh temp directory
        self.profile_dir = os.path.join(tempfile.gettempdir(), f"chrome_stealth_{self.session_id}_{self.timestamp}")
        os.makedirs(self.profile_dir, exist_ok=True)
        chrome_options.add_argument(f'--user-data-dir={self.profile_dir}')
        logger.info(f"Using fresh profile: {self.profile_dir}")
        
        # Windows Chrome 144 User-Agent
        chrome_options.add_argument(f'--user-agent={self.USER_AGENT}')
        
        # Anti-detection options
        chrome_options.add_argument('--disable-blink-features=AutomationControlled')
        chrome_options.add_argument('--disable-infobars')
        chrome_options.add_argument('--disable-popup-blocking')
        chrome_options.add_argument('--disable-notifications')
        chrome_options.add_argument('--lang=en-US,en')
        
        # SSL/Certificate options
        chrome_options.add_argument('--ignore-certificate-errors')
        chrome_options.add_argument('--ignore-ssl-errors')
        
        # CRITICAL: Hide automation indicators
        chrome_options.add_experimental_option("excludeSwitches", ["enable-automation", "enable-logging"])
        chrome_options.add_experimental_option("useAutomationExtension", False)
        
        # Disable WebRTC IP leaks and other preferences
        prefs = {
            "credentials_enable_service": False,
            "profile.password_manager_enabled": False,
            "profile.default_content_setting_values.notifications": 2,
            "profile.managed_default_content_settings.images": 1,
            "webrtc.ip_handling_policy": "disable_non_proxied_udp",
            "webrtc.multiple_routes_enabled": False,
            "webrtc.nonproxied_udp_enabled": False
        }
        chrome_options.add_experimental_option("prefs", prefs)
        
        return chrome_options
    
    def _get_seleniumwire_options(self) -> Dict[str, Any]:
        """
        Configure selenium-wire options with proxy support.
        
        Uses session ID in proxy username for IP persistence (same session = same IP).
        """
        options = {
            'verify_ssl': False
        }
        
        # Add proxy config if provided
        if self.proxy_config and self.proxy_config.get('enabled'):
            host = self.proxy_config.get('host', 'brd.superproxy.io')
            port = self.proxy_config.get('port', 33335)
            username = self.proxy_config.get('username', '')
            password = self.proxy_config.get('password', '')
            
            if username and password:
                # Add session ID for IP persistence (same session = same IP throughout)
                username_with_session = f"{username}-session-{self.session_id}"
                
                options['proxy'] = {
                    'http': f'http://{username_with_session}:{password}@{host}:{port}',
                    'https': f'http://{username_with_session}:{password}@{host}:{port}',
                    'no_proxy': 'localhost,127.0.0.1'
                }
                logger.info(f"Proxy configured: {host}:{port} (session: {self.session_id})")
        
        return options
    
    def start(self) -> bool:
        """
        Start the stealth browser.
        
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            logger.info(f"Starting stealth driver (headless={self.headless}, location={self.location})")
            
            chrome_options = self._get_chrome_options()
            seleniumwire_options = self._get_seleniumwire_options()
            
            # Create driver
            self.driver = wire_webdriver.Chrome(
                options=chrome_options,
                seleniumwire_options=seleniumwire_options
            )
            
            logger.info("Selenium-wire driver created successfully")
            
            # Add request interceptor
            self.driver.request_interceptor = self._create_request_interceptor()
            logger.info("Request interceptor configured")
            
            # Get timezone for location
            timezone = self.TIMEZONE_MAP.get(self.location.upper(), 'Asia/Kolkata')
            
            # Inject stealth JavaScript via CDP
            stealth_js = get_stealth_js(timezone)
            self.driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": stealth_js})
            logger.info(f"Stealth JavaScript injected via CDP (timezone: {timezone})")
            
            # Set timeouts
            self.driver.set_page_load_timeout(60)
            self.driver.implicitly_wait(15)
            
            logger.info("✅ Stealth driver started successfully")
            return True
            
        except Exception as e:
            logger.error(f"Failed to start stealth driver: {e}")
            return False
    
    def verify_fingerprint(self) -> Dict[str, Any]:
        """
        Verify browser fingerprint by visiting chrome://version and checking properties.
        
        Returns:
            Dict containing fingerprint information
        """
        if not self.driver:
            return {"error": "Driver not started"}
        
        result = {}
        
        try:
            # Navigate to chrome://version
            self.driver.get("chrome://version/")
            time.sleep(1)
            
            # Extract version info from page
            page_source = self.driver.page_source
            logger.info("📋 Chrome version page loaded - verifying browser fingerprint")
            
            # Extract user agent from page
            if "User Agent" in page_source:
                import re
                ua_match = re.search(r'User Agent.*?<td[^>]*>([^<]+)</td>', page_source, re.DOTALL)
                if ua_match:
                    result['page_user_agent'] = ua_match.group(1).strip()[:100]
                    logger.info(f"📋 Browser User-Agent: {result['page_user_agent']}")
            
            # Check navigator properties via JS
            nav_info = self.driver.execute_script("""
                return {
                    userAgent: navigator.userAgent,
                    platform: navigator.platform,
                    vendor: navigator.vendor,
                    webdriver: navigator.webdriver,
                    hardwareConcurrency: navigator.hardwareConcurrency,
                    deviceMemory: navigator.deviceMemory,
                    languages: navigator.languages
                };
            """)
            result['navigator'] = nav_info
            logger.info(f"📋 Navigator check - platform: {nav_info.get('platform')}, webdriver: {nav_info.get('webdriver')}, cores: {nav_info.get('hardwareConcurrency')}")
            logger.info(f"📋 User-Agent (JS): {nav_info.get('userAgent', '')[:80]}...")
            
            # Verify WebGL renderer
            webgl_info = self.driver.execute_script("""
                try {
                    const canvas = document.createElement('canvas');
                    const gl = canvas.getContext('webgl') || canvas.getContext('experimental-webgl');
                    if (gl) {
                        const debugInfo = gl.getExtension('WEBGL_debug_renderer_info');
                        if (debugInfo) {
                            return {
                                vendor: gl.getParameter(debugInfo.UNMASKED_VENDOR_WEBGL),
                                renderer: gl.getParameter(debugInfo.UNMASKED_RENDERER_WEBGL)
                            };
                        }
                    }
                    return {vendor: 'N/A', renderer: 'N/A'};
                } catch(e) {
                    return {vendor: 'Error', renderer: e.message};
                }
            """)
            result['webgl'] = webgl_info
            logger.info(f"📋 WebGL - Vendor: {webgl_info.get('vendor')}, Renderer: {webgl_info.get('renderer', '')[:60]}")
            
            return result
            
        except Exception as e:
            logger.error(f"Fingerprint verification failed: {e}")
            return {"error": str(e)}
    
    def check_ip_info(self) -> Dict[str, Any]:
        """
        Check current IP information via browserleaks.com
        
        Returns:
            Dict containing IP and location information
        """
        if not self.driver:
            return {"error": "Driver not started"}
        
        result = {}
        
        try:
            logger.info("🌐 Navigating to browserleaks.com/ip to check IP info...")
            self.driver.get("https://browserleaks.com/ip")
            time.sleep(5)  # Wait for page to fully load
            
            # Extract IP address
            try:
                ip_element = self.driver.find_element(By.ID, "client-ipv4")
                result['ip_address'] = ip_element.get_attribute("data-ip")
                logger.info(f"📍 IP Address: {result['ip_address']}")
            except Exception as e:
                logger.warning(f"Could not extract IP: {e}")
            
            # Extract location info from table rows
            try:
                rows = self.driver.find_elements(By.CSS_SELECTOR, "tbody tr")
                for row in rows:
                    try:
                        cells = row.find_elements(By.TAG_NAME, "td")
                        if len(cells) >= 2:
                            label = cells[0].text.strip()
                            value = cells[1].text.strip()
                            
                            if label == "Country":
                                result['country'] = value
                                logger.info(f"📍 Country: {value}")
                            elif label == "State/Region":
                                result['state_region'] = value
                                logger.info(f"📍 State/Region: {value}")
                            elif label == "City":
                                result['city'] = value
                                logger.info(f"📍 City: {value}")
                            elif label == "Timezone":
                                result['timezone'] = value
                                logger.info(f"📍 Timezone: {value}")
                            elif label == "ISP":
                                result['isp'] = value
                                logger.info(f"📍 ISP: {value}")
                    except:
                        continue
            except Exception as e:
                logger.warning(f"Could not extract location info: {e}")
            
            # Check for HTTP headers section
            try:
                # Navigate to headers section if available
                headers_info = self.driver.execute_script("""
                    const headersTable = document.querySelector('table.headers-table');
                    if (headersTable) {
                        const rows = headersTable.querySelectorAll('tr');
                        const headers = {};
                        rows.forEach(row => {
                            const cells = row.querySelectorAll('td');
                            if (cells.length >= 2) {
                                headers[cells[0].textContent.trim()] = cells[1].textContent.trim();
                            }
                        });
                        return headers;
                    }
                    return null;
                """)
                if headers_info:
                    result['http_headers'] = headers_info
                    logger.info(f"📋 HTTP Headers extracted")
            except:
                pass
            
            return result
            
        except Exception as e:
            logger.error(f"IP check failed: {e}")
            return {"error": str(e)}
    
    def navigate_to_linkedin(self) -> bool:
        """
        Navigate to LinkedIn homepage.
        
        Returns:
            bool: True if successful
        """
        if not self.driver:
            return False
        
        try:
            logger.info("🔗 Navigating to LinkedIn...")
            self.driver.get("https://www.linkedin.com")
            time.sleep(3)
            logger.info(f"📍 Current URL: {self.driver.current_url}")
            logger.info(f"📍 Page Title: {self.driver.title}")
            return True
        except Exception as e:
            logger.error(f"Failed to navigate to LinkedIn: {e}")
            return False
    
    def click_sign_in_with_email(self) -> bool:
        """
        Click the 'Sign in with email' button on LinkedIn homepage.
        
        Returns:
            bool: True if successful
        """
        if not self.driver:
            return False
        
        try:
            logger.info("🔍 Looking for 'Sign in with email' button...")
            
            # Wait for the button to be clickable
            wait = WebDriverWait(self.driver, 15)
            
            # Try multiple selectors
            selectors = [
                "a.sign-in-form__sign-in-cta",
                "a[data-test-id='home-hero-sign-in-cta']",
                "a[href='https://www.linkedin.com/login']",
                "//a[contains(text(), 'Sign in with email')]",
            ]
            
            button = None
            for selector in selectors:
                try:
                    if selector.startswith("//"):
                        button = wait.until(EC.element_to_be_clickable((By.XPATH, selector)))
                    else:
                        button = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, selector)))
                    if button:
                        break
                except:
                    continue
            
            if button:
                logger.info("✅ Found 'Sign in with email' button, clicking...")
                button.click()
                time.sleep(3)
                logger.info(f"📍 Redirected to: {self.driver.current_url}")
                return True
            else:
                logger.error("❌ Could not find 'Sign in with email' button")
                return False
                
        except Exception as e:
            logger.error(f"Failed to click sign in button: {e}")
            return False
    
    def enter_credentials(self, email: str, password: str) -> bool:
        """
        Enter email and password on the login page.
        
        Args:
            email: LinkedIn email/phone
            password: LinkedIn password
            
        Returns:
            bool: True if successful
        """
        if not self.driver:
            return False
        
        try:
            logger.info("🔐 Entering credentials...")
            
            wait = WebDriverWait(self.driver, 15)
            
            # Wait for and fill email field
            email_field = wait.until(EC.presence_of_element_located((By.ID, "username")))
            email_field.clear()
            email_field.send_keys(email)
            logger.info(f"✅ Email entered: {email[:3]}***")
            
            time.sleep(1)
            
            # Fill password field
            password_field = wait.until(EC.presence_of_element_located((By.ID, "password")))
            password_field.clear()
            password_field.send_keys(password)
            logger.info("✅ Password entered: ***")
            
            time.sleep(1)
            
            # Click sign in button
            sign_in_button = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "button[type='submit']")))
            logger.info("🔘 Clicking Sign In button...")
            sign_in_button.click()
            
            time.sleep(5)
            logger.info(f"📍 After login URL: {self.driver.current_url}")
            
            return True
            
        except Exception as e:
            logger.error(f"Failed to enter credentials: {e}")
            return False
    
    def check_verification_challenge(self) -> Dict[str, Any]:
        """
        Check if the current page is a verification challenge page.
        
        Detects:
        - Tap Yes verification (in-app notification)
        - Authenticator app verification
        - SMS verification
        - Email verification (suspicious login)
        - Phone registration (new phone number required)
        - reCAPTCHA security check
        - Wrong password error
        
        Returns:
            Dict containing verification status and options
        """
        if not self.driver:
            return {"error": "Driver not started"}
        
        result = {
            "verification_required": False,
            "verification_type": None,
            "resend_available": False,
            "secondary_options": [],
            "current_url": "",
            "login_success": False,
            "error_message": None
        }
        
        try:
            current_url = self.driver.current_url
            result["current_url"] = current_url
            page_source = self.driver.page_source
            page_source_lower = page_source.lower()
            
            # Check if login was successful (redirected to feed)
            if "/feed" in current_url or "/mynetwork" in current_url or "/messaging" in current_url:
                result["login_success"] = True
                result["verification_required"] = False
                logger.info("✅ Login successful! Redirected to feed.")
                return result
            
            # Check for "Wrong email or password" error
            if "wrong email or password" in page_source_lower:
                result["error_message"] = "Wrong email or password. Try again or create an account."
                logger.warning("⚠️ Wrong email or password detected")
                return result
            
            # Check for challengesV2 URL - "Check your LinkedIn app and tap Yes"
            if "checkpoint/challengesV2/" in current_url:
                logger.info("🔐 LinkedIn challengesV2 checkpoint detected")
                
                if "check your linkedin app" in page_source_lower and "tap" in page_source_lower and "yes" in page_source_lower:
                    result["verification_required"] = True
                    result["verification_type"] = "tap_yes"
                    logger.info("📱 Verification type: TAP_YES (in-app notification)")
                    
                    # Check for resend button
                    try:
                        resend_button = self.driver.find_element(By.ID, "reset-password-submit-button")
                        if resend_button and resend_button.is_displayed():
                            result["resend_available"] = True
                            logger.info("🔄 Resend button available")
                    except:
                        pass
                    
                    # Check for secondary options
                    result["secondary_options"] = self._get_secondary_options()
                    return result
            
            # Check for checkpoint/challenge or security-check URL
            if "checkpoint/challenge" in current_url or "checkpoint/rp/security-check" in current_url:
                logger.info("🔐 Security checkpoint detected")
                result["verification_required"] = True
                
                # Check for reCAPTCHA "I'm not a robot" / security check
                if "captcha-internal" in page_source or "let's do a quick security check" in page_source_lower:
                    result["verification_type"] = "captcha"
                    logger.info("🤖 Verification type: CAPTCHA (reCAPTCHA security check)")
                    return result
                
                # Check for phone number REGISTRATION page (asking to enter phone number)
                if ("enter your phone number" in page_source_lower or 
                    "confirm it's you" in page_source_lower or
                    "register-phone-challenge" in page_source or 
                    "updatePhoneNumber" in page_source):
                    result["verification_type"] = "phone_registration"
                    logger.info("📱 Verification type: PHONE_REGISTRATION (new phone number required)")
                    return result
                
                # Check for EMAIL verification (suspicious login)
                is_email_verification = (
                    "let's do a quick verification" in page_source_lower and 
                    "login attempt seems suspicious" in page_source_lower and 
                    "verification code we sent to your email" in page_source_lower
                ) or ("email-pin-challenge" in page_source)
                
                if is_email_verification or ("suspicious" in page_source_lower and "email" in page_source_lower):
                    result["verification_type"] = "email"
                    logger.info("📧 Verification type: EMAIL (suspicious login verification)")
                    return result
                
                # Check for AUTHENTICATOR APP verification
                if ("auth-app-div" in page_source or 
                    "authenticator app" in page_source_lower or 
                    "enter the code you see on your authenticator" in page_source_lower):
                    result["verification_type"] = "authenticator_app"
                    logger.info("� Verification type: AUTHENTICATOR_APP")
                    return result
                
                # Check for SMS/Phone code verification (already has phone, needs code)
                h1_elements = self.driver.find_elements(By.CSS_SELECTOR, "h1.content__header")
                for h1 in h1_elements:
                    h1_text = h1.text.strip().lower()
                    if "enter the code" in h1_text and ("sent to phone" in h1_text or "phone number" in h1_text):
                        result["verification_type"] = "sms"
                        logger.info("📲 Verification type: SMS (phone code verification)")
                        return result
                
                # Check for generic PIN input (unknown verification type)
                try:
                    pin_input = self.driver.find_element(By.CSS_SELECTOR, "input.input_verification_pin, input[name='pin']")
                    if pin_input:
                        result["verification_type"] = "unknown_pin"
                        logger.info("🔢 Verification type: UNKNOWN_PIN (generic PIN input detected)")
                        return result
                except:
                    pass
                
                # Check for "Tap Yes" on challenge page
                if "check your linkedin app" in page_source_lower or "tap yes" in page_source_lower:
                    result["verification_type"] = "tap_yes"
                    logger.info("📱 Verification type: TAP_YES (in-app notification)")
                    result["secondary_options"] = self._get_secondary_options()
                    return result
                
                # Unknown checkpoint type
                result["verification_type"] = "unknown"
                logger.warning("❓ Unknown checkpoint type detected")
                return result
            
            # Check if still on login page (might be error)
            if "/login" in current_url or "/checkpoint/lg" in current_url:
                # Check for error messages
                try:
                    error_elements = self.driver.find_elements(By.CSS_SELECTOR, ".form__label--error, .alert-error, [role='alert']")
                    for elem in error_elements:
                        if elem.text.strip():
                            result["error_message"] = elem.text.strip()
                            logger.warning(f"⚠️ Login error: {elem.text.strip()}")
                            break
                except:
                    pass
            
            return result
            
        except Exception as e:
            logger.error(f"Error checking verification challenge: {e}")
            return {"error": str(e)}
    
    def _get_secondary_options(self) -> list:
        """Get available secondary verification options from the page."""
        secondary_options = []
        
        try:
            # Check for "Verify using authenticator app" or other options
            auth_link = self.driver.find_element(By.ID, "try-another-way")
            if auth_link:
                link_text = auth_link.text.strip().lower()
                if "authenticator" in link_text:
                    secondary_options.append({
                        "type": "authenticator_app",
                        "text": auth_link.text.strip(),
                        "element_id": "try-another-way"
                    })
                    logger.info("🔑 Secondary option: Authenticator app")
                elif "sms" in link_text or "text" in link_text:
                    secondary_options.append({
                        "type": "sms",
                        "text": auth_link.text.strip(),
                        "element_id": "try-another-way"
                    })
                    logger.info("📲 Secondary option: SMS verification")
                else:
                    secondary_options.append({
                        "type": "other",
                        "text": auth_link.text.strip(),
                        "element_id": "try-another-way"
                    })
        except:
            pass
        
        # Also check for other verification links
        try:
            other_links = self.driver.find_elements(By.CSS_SELECTOR, ".try_another_way a, a[id*='try-another'], a[id*='verify']")
            for link in other_links:
                link_text = link.text.strip().lower()
                link_id = link.get_attribute("id") or ""
                
                if link_id == "try-another-way":
                    continue  # Already handled
                
                if "sms" in link_text or "text message" in link_text:
                    secondary_options.append({
                        "type": "sms",
                        "text": link.text.strip(),
                        "element_id": link_id
                    })
                    logger.info(f"📲 Secondary option: SMS - {link.text.strip()}")
                elif "authenticator" in link_text:
                    secondary_options.append({
                        "type": "authenticator_app",
                        "text": link.text.strip(),
                        "element_id": link_id
                    })
                    logger.info(f"🔑 Secondary option: Authenticator - {link.text.strip()}")
        except:
            pass
        
        return secondary_options
    
    def click_resend_button(self) -> Dict[str, Any]:
        """
        Click the resend button on the verification challenge page.
        
        Returns:
            Dict with success status
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info("🔄 Attempting to click resend button...")
            
            wait = WebDriverWait(self.driver, 10)
            
            # Try to find and click the resend button
            resend_button = wait.until(EC.element_to_be_clickable((By.ID, "reset-password-submit-button")))
            resend_button.click()
            
            logger.info("✅ Resend button clicked")
            time.sleep(2)
            
            return {
                "success": True,
                "message": "Resend button clicked successfully"
            }
            
        except Exception as e:
            logger.error(f"Failed to click resend button: {e}")
            return {"success": False, "error": str(e)}
    
    def click_secondary_option(self, option_type: str = None) -> Dict[str, Any]:
        """
        Click a secondary verification option (authenticator app or SMS).
        
        Args:
            option_type: Type of option to click ('authenticator_app', 'sms', or None for first available)
            
        Returns:
            Dict with success status and new page info
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info(f"🔄 Attempting to click secondary option: {option_type or 'first available'}...")
            
            wait = WebDriverWait(self.driver, 10)
            
            # First try the main "try-another-way" link
            try:
                link = wait.until(EC.element_to_be_clickable((By.ID, "try-another-way")))
                link_text = link.text.strip().lower()
                
                # Check if this matches the requested type
                if option_type is None:
                    # Click any available option
                    link.click()
                    logger.info(f"✅ Clicked secondary option: {link.text.strip()}")
                elif option_type == "authenticator_app" and "authenticator" in link_text:
                    link.click()
                    logger.info("✅ Clicked authenticator app option")
                elif option_type == "sms" and ("sms" in link_text or "text" in link_text):
                    link.click()
                    logger.info("✅ Clicked SMS option")
                else:
                    # Try to find other links
                    raise Exception("Option type not matched, trying other links")
                    
            except Exception as inner_e:
                # Try to find other verification links
                links = self.driver.find_elements(By.CSS_SELECTOR, ".try_another_way a, a[id*='verify'], a[id*='another']")
                clicked = False
                
                for link in links:
                    link_text = link.text.strip().lower()
                    
                    if option_type == "authenticator_app" and "authenticator" in link_text:
                        link.click()
                        clicked = True
                        logger.info("✅ Clicked authenticator app option")
                        break
                    elif option_type == "sms" and ("sms" in link_text or "text" in link_text):
                        link.click()
                        clicked = True
                        logger.info("✅ Clicked SMS option")
                        break
                    elif option_type is None and link.is_displayed():
                        link.click()
                        clicked = True
                        logger.info(f"✅ Clicked option: {link.text.strip()}")
                        break
                
                if not clicked:
                    return {"success": False, "error": f"Could not find {option_type or 'any'} option"}
            
            time.sleep(3)
            
            return {
                "success": True,
                "message": f"Secondary option clicked",
                "current_url": self.driver.current_url
            }
            
        except Exception as e:
            logger.error(f"Failed to click secondary option: {e}")
            return {"success": False, "error": str(e)}
    
    def submit_email_verification_code(self, code: str) -> Dict[str, Any]:
        """
        Submit the email verification code on the suspicious login page.
        
        Args:
            code: 6-digit email verification code
            
        Returns:
            Dict with success status, error message if any
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info(f"📧 Submitting email verification code: {code[:2]}****")
            
            wait = WebDriverWait(self.driver, 10)
            
            # Find the PIN input field
            pin_input = wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, "input.input_verification_pin, input[name='pin']")
            ))
            pin_input.clear()
            pin_input.send_keys(code)
            logger.info("✅ Email code entered")
            
            time.sleep(1)
            
            # Click submit button
            submit_button = wait.until(EC.element_to_be_clickable(
                (By.CSS_SELECTOR, "button[type='submit'], #email-pin-submit-button")
            ))
            logger.info("🔘 Clicking Submit button...")
            submit_button.click()
            
            time.sleep(5)
            
            current_url = self.driver.current_url
            logger.info(f"📍 After submit URL: {current_url}")
            
            # Check if redirected to feed (success)
            if "/feed" in current_url or "/mynetwork" in current_url or "/messaging" in current_url:
                logger.info("✅ Email verification successful! Redirected to feed.")
                return {
                    "success": True,
                    "verified": True,
                    "current_url": current_url,
                    "page_title": self.driver.title
                }
            
            # Check for error message on the page
            page_source = self.driver.page_source
            if "checkpoint" in current_url or "challenge" in current_url:
                # Check for error banner
                try:
                    error_banner = self.driver.find_element(By.CSS_SELECTOR, ".body__banner--error:not(.hidden__imp)")
                    if error_banner:
                        error_span = error_banner.find_element(By.CSS_SELECTOR, "span[role='alert']")
                        error_text = error_span.text.strip()
                        if error_text:
                            logger.warning(f"⚠️ Email verification error: {error_text}")
                            return {
                                "success": False,
                                "verified": False,
                                "error": error_text,
                                "current_url": current_url
                            }
                except:
                    pass
                
                return {
                    "success": False,
                    "verified": False,
                    "error": "Verification failed - still on challenge page",
                    "current_url": current_url
                }
            
            return {
                "success": False,
                "verified": False,
                "error": "Unknown verification state",
                "current_url": current_url
            }
            
        except Exception as e:
            logger.error(f"Error submitting email verification code: {e}")
            return {"success": False, "error": str(e)}
    
    def submit_sms_code(self, code: str) -> Dict[str, Any]:
        """
        Submit the SMS verification code.
        
        Args:
            code: 6-digit SMS verification code
            
        Returns:
            Dict with success status, error message if any
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info(f"📲 Submitting SMS verification code: {code[:2]}****")
            
            wait = WebDriverWait(self.driver, 10)
            
            # Find the PIN input field
            pin_input = wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, "input.input_verification_pin, input[name='pin']")
            ))
            pin_input.clear()
            pin_input.send_keys(code)
            logger.info("✅ SMS code entered")
            
            time.sleep(1)
            
            # Click submit button
            submit_button = wait.until(EC.element_to_be_clickable(
                (By.CSS_SELECTOR, "button[type='submit'], #two-step-submit-button")
            ))
            logger.info("🔘 Clicking Submit button...")
            submit_button.click()
            
            time.sleep(5)
            
            current_url = self.driver.current_url
            logger.info(f"📍 After submit URL: {current_url}")
            
            # Check if redirected to feed (success)
            if "/feed" in current_url or "/mynetwork" in current_url or "/messaging" in current_url:
                logger.info("✅ SMS verification successful! Redirected to feed.")
                return {
                    "success": True,
                    "verified": True,
                    "current_url": current_url,
                    "page_title": self.driver.title
                }
            
            # Check for error message
            if "checkpoint" in current_url or "challenge" in current_url:
                try:
                    error_banner = self.driver.find_element(By.CSS_SELECTOR, ".body__banner--error:not(.hidden__imp)")
                    if error_banner:
                        error_span = error_banner.find_element(By.CSS_SELECTOR, "span[role='alert']")
                        error_text = error_span.text.strip()
                        if error_text:
                            logger.warning(f"⚠️ SMS verification error: {error_text}")
                            return {
                                "success": False,
                                "verified": False,
                                "error": error_text,
                                "current_url": current_url
                            }
                except:
                    pass
                
                return {
                    "success": False,
                    "verified": False,
                    "error": "Verification failed - still on challenge page",
                    "current_url": current_url
                }
            
            return {
                "success": False,
                "verified": False,
                "error": "Unknown verification state",
                "current_url": current_url
            }
            
        except Exception as e:
            logger.error(f"Error submitting SMS verification code: {e}")
            return {"success": False, "error": str(e)}
    
    def submit_phone_number(self, phone_number: str, country_code: str = "+91") -> Dict[str, Any]:
        """
        Submit phone number for phone registration verification.
        
        Args:
            phone_number: Phone number without country code
            country_code: Country code (default: +91 for India)
            
        Returns:
            Dict with success status
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info(f"📱 Submitting phone number: {country_code} {phone_number[:3]}****")
            
            wait = WebDriverWait(self.driver, 10)
            
            # Try to find country code dropdown if exists
            try:
                country_select = self.driver.find_element(By.CSS_SELECTOR, "select[name='countryCode'], select#country-code")
                if country_select:
                    from selenium.webdriver.support.ui import Select
                    select = Select(country_select)
                    # Try to select by value or visible text
                    try:
                        select.select_by_value(country_code)
                    except:
                        try:
                            select.select_by_visible_text(country_code)
                        except:
                            logger.warning(f"Could not select country code: {country_code}")
            except:
                pass
            
            # Find phone number input
            phone_input = wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, "input[name='phoneNumber'], input[type='tel'], input#phone-number")
            ))
            phone_input.clear()
            phone_input.send_keys(phone_number)
            logger.info("✅ Phone number entered")
            
            time.sleep(1)
            
            # Click submit button
            submit_button = wait.until(EC.element_to_be_clickable(
                (By.CSS_SELECTOR, "button[type='submit'], #register-phone-submit-button")
            ))
            logger.info("🔘 Clicking Submit button...")
            submit_button.click()
            
            time.sleep(5)
            
            current_url = self.driver.current_url
            page_source = self.driver.page_source
            logger.info(f"📍 After submit URL: {current_url}")
            
            # Check if we're now on SMS code verification page
            if "enter the code" in page_source.lower() and "sent" in page_source.lower():
                logger.info("✅ Phone registered! Now waiting for SMS code.")
                return {
                    "success": True,
                    "next_step": "sms_code",
                    "message": "Phone number registered. Please enter the SMS code.",
                    "current_url": current_url
                }
            
            # Check if redirected to feed (success without SMS)
            if "/feed" in current_url or "/mynetwork" in current_url:
                logger.info("✅ Phone registration successful! Redirected to feed.")
                return {
                    "success": True,
                    "verified": True,
                    "current_url": current_url,
                    "page_title": self.driver.title
                }
            
            # Check for error
            try:
                error_elements = self.driver.find_elements(By.CSS_SELECTOR, ".form__label--error, .alert-error, [role='alert']")
                for elem in error_elements:
                    if elem.text.strip():
                        logger.warning(f"⚠️ Phone registration error: {elem.text.strip()}")
                        return {
                            "success": False,
                            "error": elem.text.strip(),
                            "current_url": current_url
                        }
            except:
                pass
            
            return {
                "success": False,
                "error": "Unknown state after phone submission",
                "current_url": current_url
            }
            
        except Exception as e:
            logger.error(f"Error submitting phone number: {e}")
            return {"success": False, "error": str(e)}
    
    def login_with_cookies(self, cookies: Dict[str, str]) -> Dict[str, Any]:
        """
        Login to LinkedIn using provided cookies.
        
        Args:
            cookies: Dict with cookie values (li_at, JSESSIONID, bcookie, bscookie, lidc, lang, timezone)
            
        Returns:
            Dict with login status and session data if successful
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info("🍪 Attempting cookie-based login...")
            
            # First navigate to LinkedIn to set the domain
            logger.info("📍 Navigating to LinkedIn...")
            
            # Increase timeout for slow proxy connections
            original_timeout = self.driver.timeouts.page_load
            try:
                self.driver.set_page_load_timeout(120)  # 2 minutes for slow proxies
                self.driver.get("https://www.linkedin.com")
            except Exception as timeout_err:
                logger.warning(f"⚠️ Initial page load timeout: {str(timeout_err)[:50]}")
            finally:
                try:
                    self.driver.set_page_load_timeout(original_timeout)
                except:
                    pass
            
            time.sleep(2)
            
            # Clear existing cookies
            self.driver.delete_all_cookies()
            logger.info("🗑️ Cleared existing cookies")
            
            # Define cookie configurations
            cookie_configs = {
                "li_at": {"domain": ".linkedin.com", "path": "/", "secure": True, "httpOnly": True},
                "JSESSIONID": {"domain": ".linkedin.com", "path": "/", "secure": True, "httpOnly": False},
                "bcookie": {"domain": ".linkedin.com", "path": "/", "secure": True, "httpOnly": False},
                "bscookie": {"domain": ".linkedin.com", "path": "/", "secure": True, "httpOnly": True},
                "lidc": {"domain": ".linkedin.com", "path": "/", "secure": True, "httpOnly": False},
                "lang": {"domain": ".linkedin.com", "path": "/", "secure": True, "httpOnly": False},
                "timezone": {"domain": ".linkedin.com", "path": "/", "secure": False, "httpOnly": False}
            }
            
            # Set each provided cookie
            cookies_set = []
            for cookie_name, cookie_value in cookies.items():
                if cookie_value and cookie_name in cookie_configs:
                    config = cookie_configs[cookie_name]
                    cookie_dict = {
                        "name": cookie_name,
                        "value": cookie_value,
                        "domain": config["domain"],
                        "path": config["path"],
                        "secure": config["secure"]
                    }
                    
                    try:
                        self.driver.add_cookie(cookie_dict)
                        cookies_set.append(cookie_name)
                        logger.info(f"✅ Set cookie: {cookie_name}")
                    except Exception as e:
                        logger.warning(f"⚠️ Failed to set cookie {cookie_name}: {e}")
            
            logger.info(f"🍪 Set {len(cookies_set)} cookies: {cookies_set}")
            
            # Navigate to LinkedIn feed to verify login
            logger.info("📍 Navigating to LinkedIn feed...")
            
            # Increase timeout for slow proxy connections
            original_timeout = self.driver.timeouts.page_load
            try:
                self.driver.set_page_load_timeout(120)  # 2 minutes for slow proxies
                self.driver.get("https://www.linkedin.com/feed/")
            except Exception as timeout_err:
                # Page may have loaded partially - check URL anyway
                logger.warning(f"⚠️ Page load timeout (may still be successful): {str(timeout_err)[:50]}")
            finally:
                try:
                    self.driver.set_page_load_timeout(original_timeout)
                except:
                    pass
            
            time.sleep(3)
            
            current_url = self.driver.current_url
            logger.info(f"📍 Current URL: {current_url}")
            
            # Check if login was successful
            if "/feed" in current_url:
                logger.info("✅ Cookie-based login successful! On feed page.")
                
                # Extract session data
                session_data = self.get_session_data()
                
                return {
                    "success": True,
                    "login_success": True,
                    "message": "Cookie-based login successful",
                    "current_url": current_url,
                    "cookies_set": cookies_set,
                    "session_data": session_data.get("profile", {}),
                    "cookies": session_data.get("cookies", {})
                }
            
            # Check if redirected to login page (cookies invalid/expired)
            elif "/login" in current_url or "/checkpoint" in current_url or "/authwall" in current_url:
                logger.warning("⚠️ Cookie-based login failed - redirected to login/checkpoint")
                return {
                    "success": False,
                    "login_success": False,
                    "error": "Cookies are invalid or expired. Please provide fresh cookies.",
                    "current_url": current_url,
                    "cookies_set": cookies_set
                }
            
            else:
                logger.warning(f"⚠️ Unexpected redirect: {current_url}")
                return {
                    "success": False,
                    "login_success": False,
                    "error": f"Unexpected redirect to: {current_url}",
                    "current_url": current_url,
                    "cookies_set": cookies_set
                }
            
        except Exception as e:
            logger.error(f"Error during cookie-based login: {e}")
            return {"success": False, "error": str(e)}
    
    def extract_linkedin_cookies(self) -> Dict[str, Any]:
        """
        Extract important LinkedIn cookies after successful login.
        
        Extracts: li_at, JSESSIONID, bcookie, bscookie, lidc, lang, timezone
        
        Returns:
            Dict with cookies in JSON format
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info("🍪 Extracting LinkedIn cookies...")
            
            all_cookies = self.driver.get_cookies()
            
            # Target cookies to extract
            target_cookies = ["li_at", "JSESSIONID", "bcookie", "bscookie", "lidc", "lang", "timezone"]
            
            extracted_cookies = {}
            for cookie in all_cookies:
                cookie_name = cookie.get("name", "")
                if cookie_name in target_cookies:
                    extracted_cookies[cookie_name] = {
                        "value": cookie.get("value", ""),
                        "domain": cookie.get("domain", ""),
                        "path": cookie.get("path", ""),
                        "secure": cookie.get("secure", False),
                        "httpOnly": cookie.get("httpOnly", False),
                        "expiry": cookie.get("expiry", None)
                    }
                    logger.info(f"✅ Extracted cookie: {cookie_name}")
            
            # Check which cookies were found
            found_cookies = list(extracted_cookies.keys())
            missing_cookies = [c for c in target_cookies if c not in found_cookies]
            
            if missing_cookies:
                logger.warning(f"⚠️ Missing cookies: {missing_cookies}")
            
            return {
                "success": True,
                "cookies": extracted_cookies,
                "found": found_cookies,
                "missing": missing_cookies
            }
            
        except Exception as e:
            logger.error(f"Error extracting cookies: {e}")
            return {"success": False, "error": str(e)}
    
    def extract_profile_from_feed_card(self) -> Dict[str, Any]:
        """
        Extract profile information from the identity card on the feed page.
        
        This is the primary method - extracts from the left sidebar card on feed.
        
        Extracts: first_name, last_name, headline, profile_url, location, 
                  company, account_type (premium/basic), profile_image_url
        
        Returns:
            Dict with profile information
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info("👤 Extracting profile info from feed card...")
            
            wait = WebDriverWait(self.driver, 10)
            
            profile_info = {
                "first_name": None,
                "last_name": None,
                "full_name": None,
                "headline": None,
                "profile_url": None,
                "profile_image_url": None,
                "location": None,
                "company": None,
                "company_logo_url": None,
                "account_type": "basic",  # Default to basic
                "has_sales_navigator": False  # Sales Navigator access
            }
            
            # Find the identity card using data-view-name="identity-self-profile"
            try:
                identity_link = wait.until(EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "a[data-view-name='identity-self-profile']")
                ))
                profile_url = identity_link.get_attribute("href")
                if profile_url:
                    profile_info["profile_url"] = profile_url
                    # Extract username from URL
                    if "/in/" in profile_url:
                        username = profile_url.split("/in/")[1].rstrip("/")
                        profile_info["username"] = username
                    logger.info(f"✅ Profile URL: {profile_url}")
            except Exception as e:
                logger.warning(f"Could not extract profile URL: {e}")
            
            # Extract name - look for the name in the card
            # Based on new HTML: <p class="f5823fe9 _958d30d5 d0b4616e bdcd787c _35d6b344 _973b0372 f2bd7a36 _0b472eb9">Gowtham M</p>
            try:
                name_element = self.driver.find_element(
                    By.CSS_SELECTOR, "a[data-view-name='identity-self-profile'] p._958d30d5, a[data-view-name='identity-self-profile'] p.d0b4616e"
                )
                full_name = name_element.text.strip()
                profile_info["full_name"] = full_name
                
                # Split into first and last name
                name_parts = full_name.split(' ', 1)
                profile_info["first_name"] = name_parts[0] if name_parts else None
                profile_info["last_name"] = name_parts[1] if len(name_parts) > 1 else None
                logger.info(f"✅ Name: {full_name}")
            except Exception as e:
                logger.warning(f"Could not extract name with primary selector: {e}")
                # Fallback: try finding any p tag with the name pattern
                try:
                    p_elements = self.driver.find_elements(By.CSS_SELECTOR, "a[data-view-name='identity-self-profile'] p")
                    for p in p_elements:
                        text = p.text.strip()
                        # Name is usually short and doesn't contain common keywords
                        if text and len(text) < 50 and len(text) > 2:
                            if not any(x in text.lower() for x in ['premium', 'chennai', 'bangalore', 'india', 'engineer', 'developer', '|', '•']):
                                profile_info["full_name"] = text
                                name_parts = text.split(' ', 1)
                                profile_info["first_name"] = name_parts[0] if name_parts else None
                                profile_info["last_name"] = name_parts[1] if len(name_parts) > 1 else None
                                logger.info(f"✅ Name (fallback): {text}")
                                break
                except:
                    pass
            
            # Extract headline - job title/description
            try:
                # Based on new HTML: <p class="f5823fe9 _4489a516 _09317926 bdcd787c...">headline text</p>
                headline_elements = self.driver.find_elements(
                    By.CSS_SELECTOR, "a[data-view-name='identity-self-profile'] p._09317926, a[data-view-name='identity-self-profile'] p._4489a516"
                )
                for elem in headline_elements:
                    text = elem.text.strip()
                    # Headline is usually longer than 5 chars and not the name or location
                    if text and len(text) > 5:
                        # Skip if it's the same as full_name or looks like a location
                        if text == profile_info.get("full_name"):
                            continue
                        # Skip if it looks like a location (short text with comma or common location words)
                        if len(text) < 30 and (',' in text or text.lower() in ['india', 'united states', 'usa', 'uk']):
                            continue
                        profile_info["headline"] = text
                        logger.info(f"✅ Headline: {text[:60]}...")
                        break
            except Exception as e:
                logger.warning(f"Could not extract headline: {e}")
            
            # Extract location
            try:
                # Based on new HTML: <p class="f5823fe9 _4489a516 ca3d9c80 ... _822563a7 a2217112">Chennai, Tamil Nadu</p>
                location_elements = self.driver.find_elements(
                    By.CSS_SELECTOR, "a[data-view-name='identity-self-profile'] p._822563a7, a[data-view-name='identity-self-profile'] p.a2217112"
                )
                for elem in location_elements:
                    text = elem.text.strip()
                    if text and len(text) < 100:
                        profile_info["location"] = text
                        logger.info(f"✅ Location: {text}")
                        break
            except Exception as e:
                logger.warning(f"Could not extract location: {e}")
            
            # Extract company info
            try:
                # Company link is usually a separate identity-self-profile link with company logo
                company_links = self.driver.find_elements(
                    By.CSS_SELECTOR, "a[data-view-name='identity-self-profile'] figure + p"
                )
                for elem in company_links:
                    text = elem.text.strip()
                    if text and len(text) < 100 and text != profile_info.get("full_name"):
                        profile_info["company"] = text
                        logger.info(f"✅ Company: {text}")
                        break
            except:
                pass
            
            # Extract profile image URL and base64
            try:
                profile_img = self.driver.find_element(
                    By.CSS_SELECTOR, "a[data-view-name='identity-self-profile'] figure img[src*='profile-displayphoto']"
                )
                img_url = profile_img.get_attribute("src")
                if img_url:
                    # Fix URL encoding - replace \u0026 with &
                    img_url = img_url.replace("\u0026", "&")
                    profile_info["profile_image_url"] = img_url
                    logger.info(f"✅ Profile image URL extracted")
            except:
                pass
            
            # Extract company logo URL
            try:
                company_img = self.driver.find_element(
                    By.CSS_SELECTOR, "a[data-view-name='identity-self-profile'] figure img[src*='company-logo']"
                )
                img_url = company_img.get_attribute("src")
                if img_url:
                    # Fix URL encoding - replace \u0026 with &
                    img_url = img_url.replace("\u0026", "&")
                    profile_info["company_logo_url"] = img_url
                    logger.info(f"✅ Company logo URL extracted")
            except:
                pass
            
            # Check for Premium account
            # Look for premium indicators: "linkedin-bug-premium" icon or "Premium" text
            try:
                page_source = self.driver.page_source
                
                # Check for premium badge icon (linkedin-bug-premium-v2)
                premium_indicators = [
                    "linkedin-bug-premium",
                    'id="linkedin-bug-premium',
                    ">Premium<",
                    "Premium</p>"
                ]
                
                is_premium = any(indicator in page_source for indicator in premium_indicators)
                
                if is_premium:
                    profile_info["account_type"] = "premium"
                    logger.info("✅ Account type: PREMIUM")
                else:
                    profile_info["account_type"] = "basic"
                    logger.info("✅ Account type: BASIC")
            except Exception as e:
                logger.warning(f"Could not determine account type: {e}")
            
            # Check for Sales Navigator access
            try:
                page_source = self.driver.page_source
                
                # Look for Sales Navigator link in navbar
                sales_nav_indicators = [
                    "nav-spotlight-sales-navigator",
                    "sales-navigator-small",
                    'id="sales-navigator',
                    "linkedin.com/sales/",
                    ">Sales Nav<"
                ]
                
                has_sales_nav = any(indicator in page_source for indicator in sales_nav_indicators)
                
                if has_sales_nav:
                    profile_info["has_sales_navigator"] = True
                    logger.info("✅ Sales Navigator: ENABLED")
                else:
                    profile_info["has_sales_navigator"] = False
                    logger.info("✅ Sales Navigator: NOT AVAILABLE")
            except Exception as e:
                logger.warning(f"Could not determine Sales Navigator status: {e}")
            
            return {
                "success": True,
                "profile": profile_info
            }
            
        except Exception as e:
            logger.error(f"Error extracting profile from feed card: {e}")
            return {"success": False, "error": str(e)}
    
    def click_profile_menu_and_extract_info(self) -> Dict[str, Any]:
        """
        Fallback method: Click the profile button in the navbar and extract profile information.
        
        Use this if extract_profile_from_feed_card fails.
        
        Extracts: first_name, last_name, headline, profile_url, account_type (premium/basic)
        
        Returns:
            Dict with profile information
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info("👤 Fallback: Clicking profile menu button...")
            
            wait = WebDriverWait(self.driver, 10)
            
            # Click the "Me" button in the navbar (profile dropdown)
            # Using data-view-name="navigation-settings" which is the Me button
            try:
                me_button = wait.until(EC.element_to_be_clickable(
                    (By.CSS_SELECTOR, "button[data-view-name='navigation-settings']")
                ))
                me_button.click()
                logger.info("✅ Clicked Me button")
            except:
                # Fallback: try finding by aria-label
                me_button = wait.until(EC.element_to_be_clickable(
                    (By.CSS_SELECTOR, "button[aria-label*='Me'], button[aria-expanded]")
                ))
                me_button.click()
                logger.info("✅ Clicked Me button (fallback)")
            
            time.sleep(2)
            
            # Wait for the dropdown menu to appear
            profile_info = {
                "first_name": None,
                "last_name": None,
                "full_name": None,
                "headline": None,
                "profile_url": None,
                "profile_image_url": None,
                "location": None,
                "company": None,
                "company_logo_url": None,
                "account_type": "basic",  # Default to basic
                "has_sales_navigator": False  # Sales Navigator access
            }
            
            # Extract profile info from the dropdown
            try:
                # Find the profile link in dropdown
                profile_link = wait.until(EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "a[href*='/in/'][data-view-name='nav-me-settings-view-profile'], a[href*='/in/']")
                ))
                profile_url = profile_link.get_attribute("href")
                if profile_url:
                    profile_info["profile_url"] = profile_url
                    # Extract username from URL
                    if "/in/" in profile_url:
                        username = profile_url.split("/in/")[1].rstrip("/")
                        profile_info["username"] = username
                    logger.info(f"✅ Profile URL: {profile_url}")
            except Exception as e:
                logger.warning(f"Could not extract profile URL: {e}")
            
            # Extract name from the dropdown
            try:
                # The name is in a <p> tag with specific classes
                name_element = self.driver.find_element(
                    By.CSS_SELECTOR, "div[popover='manual'] p.d6702861._91c4cb4c"
                )
                full_name = name_element.text.strip()
                # Remove any extra characters (like premium badge text)
                full_name = full_name.split('\n')[0].strip()
                profile_info["full_name"] = full_name
                
                # Split into first and last name
                name_parts = full_name.split(' ', 1)
                profile_info["first_name"] = name_parts[0] if name_parts else None
                profile_info["last_name"] = name_parts[1] if len(name_parts) > 1 else None
                logger.info(f"✅ Name: {full_name}")
            except Exception as e:
                logger.warning(f"Could not extract name: {e}")
                # Fallback: try different selector
                try:
                    name_elements = self.driver.find_elements(By.CSS_SELECTOR, "div[popover='manual'] p")
                    for elem in name_elements:
                        text = elem.text.strip()
                        if text and len(text) < 50 and not any(x in text.lower() for x in ['premium', 'settings', 'help', 'sign out', 'account', 'manage']):
                            profile_info["full_name"] = text.split('\n')[0].strip()
                            name_parts = profile_info["full_name"].split(' ', 1)
                            profile_info["first_name"] = name_parts[0] if name_parts else None
                            profile_info["last_name"] = name_parts[1] if len(name_parts) > 1 else None
                            logger.info(f"✅ Name (fallback): {profile_info['full_name']}")
                            break
                except:
                    pass
            
            # Extract headline
            try:
                # Headline is usually the second <p> tag with longer text
                headline_element = self.driver.find_element(
                    By.CSS_SELECTOR, "div[popover='manual'] p.d6702861._06170c11"
                )
                headline = headline_element.text.strip()
                if headline and len(headline) > 10:
                    profile_info["headline"] = headline
                    logger.info(f"✅ Headline: {headline[:50]}...")
            except Exception as e:
                logger.warning(f"Could not extract headline: {e}")
            
            # Extract profile image URL
            try:
                profile_img = self.driver.find_element(
                    By.CSS_SELECTOR, "div[popover='manual'] figure img[src*='media.licdn.com']"
                )
                img_url = profile_img.get_attribute("src")
                if img_url:
                    # Fix URL encoding - replace \u0026 with &
                    img_url = img_url.replace("\u0026", "&")
                    profile_info["profile_image_url"] = img_url
                    logger.info(f"✅ Profile image URL extracted")
            except:
                pass
            
            # Extract company logo URL
            try:
                company_img = self.driver.find_element(
                    By.CSS_SELECTOR, "div[popover='manual'] figure img[src*='company-logo']"
                )
                img_url = company_img.get_attribute("src")
                if img_url:
                    # Fix URL encoding - replace \u0026 with &
                    img_url = img_url.replace("\u0026", "&")
                    profile_info["company_logo_url"] = img_url
                    logger.info(f"✅ Company logo URL extracted")
            except:
                pass
            
            # Check for Premium account
            try:
                # Look for premium indicator (premium-chip icon or premium features link)
                page_source = self.driver.page_source
                
                # Check for premium chip icon in the dropdown
                premium_indicators = [
                    "premium-chip",
                    "Premium features",
                    "nav-me-my-premium",
                    "linkedin.com/premium"
                ]
                
                is_premium = any(indicator in page_source for indicator in premium_indicators)
                
                if is_premium:
                    profile_info["account_type"] = "premium"
                    logger.info("✅ Account type: PREMIUM")
                else:
                    profile_info["account_type"] = "basic"
                    logger.info("✅ Account type: BASIC")
            except Exception as e:
                logger.warning(f"Could not determine account type: {e}")
            
            # Check for Sales Navigator access
            try:
                page_source = self.driver.page_source
                
                # Look for Sales Navigator link in navbar
                sales_nav_indicators = [
                    "nav-spotlight-sales-navigator",
                    "sales-navigator-small",
                    'id="sales-navigator',
                    "linkedin.com/sales/",
                    ">Sales Nav<"
                ]
                
                has_sales_nav = any(indicator in page_source for indicator in sales_nav_indicators)
                
                if has_sales_nav:
                    profile_info["has_sales_navigator"] = True
                    logger.info("✅ Sales Navigator: ENABLED")
                else:
                    profile_info["has_sales_navigator"] = False
                    logger.info("✅ Sales Navigator: NOT AVAILABLE")
            except Exception as e:
                logger.warning(f"Could not determine Sales Navigator status: {e}")
            
            # Close the dropdown by clicking elsewhere or pressing Escape
            try:
                from selenium.webdriver.common.keys import Keys
                self.driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
            except:
                pass
            
            return {
                "success": True,
                "profile": profile_info
            }
            
        except Exception as e:
            logger.error(f"Error extracting profile info: {e}")
            return {"success": False, "error": str(e)}
    
    def get_session_data(self) -> Dict[str, Any]:
        """
        Get complete session data including cookies and profile info.
        
        This is a convenience method that extracts both cookies and profile info.
        Primary: Extracts profile from feed card (no clicking required)
        Fallback: Clicks navbar menu if feed card extraction fails
        
        Returns:
            Dict with cookies and profile information
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            # Check if we're on the feed page
            current_url = self.driver.current_url
            if "/feed" not in current_url and "/mynetwork" not in current_url:
                return {
                    "success": False,
                    "error": "Not logged in. Please complete login first.",
                    "current_url": current_url
                }
            
            # Extract cookies
            cookies_result = self.extract_linkedin_cookies()
            
            # Extract profile info - try feed card first, then fallback to navbar
            profile_result = self.extract_profile_from_feed_card()
            
            # If feed card extraction failed or got incomplete data, try navbar fallback
            if not profile_result.get("success") or not profile_result.get("profile", {}).get("full_name"):
                logger.info("📋 Feed card extraction incomplete, trying navbar fallback...")
                profile_result = self.click_profile_menu_and_extract_info()
            
            return {
                "success": True,
                "cookies": cookies_result.get("cookies", {}),
                "cookies_found": cookies_result.get("found", []),
                "cookies_missing": cookies_result.get("missing", []),
                "profile": profile_result.get("profile", {}),
                "current_url": current_url
            }
            
        except Exception as e:
            logger.error(f"Error getting session data: {e}")
            return {"success": False, "error": str(e)}
    
    def submit_authenticator_code(self, code: str) -> Dict[str, Any]:
        """
        Submit the authenticator app code on the verification page.
        
        Args:
            code: 6-digit authenticator code
            
        Returns:
            Dict with success status, error message if any
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info(f"🔐 Submitting authenticator code: {code[:2]}****")
            
            wait = WebDriverWait(self.driver, 10)
            
            # Find the PIN input field
            pin_input = wait.until(EC.presence_of_element_located((By.ID, "input__phone_verification_pin")))
            pin_input.clear()
            pin_input.send_keys(code)
            logger.info("✅ Code entered")
            
            time.sleep(1)
            
            # Click submit button
            submit_button = wait.until(EC.element_to_be_clickable((By.ID, "two-step-submit-button")))
            logger.info("🔘 Clicking Submit button...")
            submit_button.click()
            
            time.sleep(5)
            
            current_url = self.driver.current_url
            logger.info(f"📍 After submit URL: {current_url}")
            
            # Check if redirected to feed (success)
            if "/feed" in current_url or "/mynetwork" in current_url or "/messaging" in current_url:
                logger.info("✅ Authenticator verification successful! Redirected to feed.")
                return {
                    "success": True,
                    "verified": True,
                    "current_url": current_url,
                    "page_title": self.driver.title
                }
            
            # Check for error message on the page
            if "/checkpoint/challenge" in current_url:
                try:
                    # Check for error banner
                    error_banner = self.driver.find_element(By.CSS_SELECTOR, ".body__banner--error:not(.hidden__imp)")
                    if error_banner:
                        error_span = error_banner.find_element(By.CSS_SELECTOR, "span[role='alert']")
                        error_text = error_span.text.strip()
                        if error_text:
                            logger.warning(f"⚠️ Verification error: {error_text}")
                            return {
                                "success": False,
                                "verified": False,
                                "error": error_text,
                                "current_url": current_url
                            }
                except:
                    pass
                
                # Still on challenge page but no visible error
                return {
                    "success": False,
                    "verified": False,
                    "error": "Verification failed - still on challenge page",
                    "current_url": current_url
                }
            
            # Unknown state
            return {
                "success": False,
                "verified": False,
                "error": "Unknown verification state",
                "current_url": current_url
            }
            
        except Exception as e:
            logger.error(f"Error submitting authenticator code: {e}")
            return {"success": False, "error": str(e)}
    
    def wait_for_verification_complete(self, timeout: int = 60, poll_interval: int = 3) -> Dict[str, Any]:
        """
        Wait for verification to complete (user taps Yes on mobile).
        Polls the page to check if redirected to feed.
        
        Args:
            timeout: Maximum time to wait in seconds
            poll_interval: How often to check in seconds
            
        Returns:
            Dict with verification result
        """
        if not self.driver:
            return {"success": False, "error": "Driver not started"}
        
        try:
            logger.info(f"⏳ Waiting for verification (timeout: {timeout}s)...")
            
            start_time = time.time()
            
            while time.time() - start_time < timeout:
                current_url = self.driver.current_url
                
                # Check if redirected to feed (success)
                if "/feed" in current_url or "/mynetwork" in current_url or "/messaging" in current_url:
                    logger.info("✅ Verification complete! Redirected to feed.")
                    return {
                        "success": True,
                        "verified": True,
                        "current_url": current_url,
                        "page_title": self.driver.title
                    }
                
                # Still on challenge page, keep waiting
                logger.info(f"⏳ Still waiting... ({int(time.time() - start_time)}s elapsed)")
                time.sleep(poll_interval)
            
            # Timeout reached
            logger.warning("⏰ Verification timeout reached")
            return {
                "success": False,
                "verified": False,
                "timeout": True,
                "current_url": self.driver.current_url
            }
            
        except Exception as e:
            logger.error(f"Error waiting for verification: {e}")
            return {"success": False, "error": str(e)}
    
    def get_driver(self) -> Optional[wire_webdriver.Chrome]:
        """Get the underlying WebDriver instance."""
        return self.driver
    
    def quit(self):
        """Quit the browser and cleanup."""
        if self.driver:
            try:
                self.driver.quit()
                logger.info("✅ Browser closed")
            except Exception as e:
                logger.warning(f"Error closing browser: {e}")
            finally:
                self.driver = None
